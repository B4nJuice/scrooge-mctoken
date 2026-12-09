"""Unit tests for the safety-critical logic. Run: python3 -m unittest discover tests"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="scrooge-unit-")
os.environ["SCROOGE_CONFIG_DIR"] = str(Path(TMP) / "cfg")
os.environ["SCROOGE_FCC_ENV"] = str(Path(TMP) / "fcc.env")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scrooge"))
import scrooge as s  # noqa: E402


class Safety(unittest.TestCase):
    def setUp(self):
        self.cfg = s.load_config()
        Path(os.environ["SCROOGE_FCC_ENV"]).unlink(missing_ok=True)

    def test_free_patterns(self):
        self.assertTrue(s.is_free("kilo/kilo-auto/free", self.cfg))
        self.assertTrue(s.is_free("open_router/qwen/qwen3-coder:free", self.cfg))
        self.assertTrue(s.is_free("nvidia_nim/z-ai/glm-5.2", self.cfg))
        self.assertFalse(s.is_free("open_router/anthropic/claude-opus-5", self.cfg))  # paid model on allowed provider
        self.assertFalse(s.is_free("kilo/anthropic/claude-sonnet-5", self.cfg))
        self.assertFalse(s.is_free("anthropic/claude-opus-5-5", self.cfg))
        self.assertFalse(s.is_free("groq/llama", self.cfg))  # known but not allowlisted
        self.assertFalse(s.is_free("nomodel", self.cfg))

    def test_defaults_are_safe(self):
        self.assertEqual(s.safety_problems(self.cfg), [])

    def test_paid_fcc_fallback_is_caught(self):
        s.set_env(s.FCC_ENV, "MODEL", "kilo/kilo-auto/free")
        s.set_env(s.FCC_ENV, "MODEL_FALLBACKS", '[{"model":"anthropic/claude-opus-5-5","key":1}]')
        probs = s.safety_problems(self.cfg)
        self.assertEqual(len(probs), 1)
        self.assertIn("MODEL_FALLBACKS", probs[0])

    def test_paid_flag_and_chain(self):
        cfg = s.merge(self.cfg, {"safety": {"allow_paid_fallback": True},
                                 "coder": {"fallbacks": ["open_router/openai/gpt-5.5"]}})
        self.assertEqual(len(s.safety_problems(cfg)), 2)

    def test_coder_env_strips_anthropic(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-test"
        os.environ["CLAUDE_CODE_USE_BEDROCK"] = "1"
        try:
            env = s.coder_env()
        finally:
            del os.environ["ANTHROPIC_API_KEY"], os.environ["CLAUDE_CODE_USE_BEDROCK"]
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)
        self.assertEqual(env["SCROOGE_ROLE"], "coder")
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(s.CODER_HOME))

    def test_provider_failure(self):
        self.assertTrue(s.provider_failure({"is_error": True, "api_error": "rate_limit", "result": ""}))
        self.assertTrue(s.provider_failure({"is_error": True, "result": "API Error: 429 Too Many Requests"}))
        self.assertFalse(s.provider_failure({"is_error": True, "subtype": "error_max_turns", "result": "stopped"}))
        self.assertFalse(s.provider_failure({"is_error": False, "result": "rate limit handling added"}))


class Files(unittest.TestCase):
    def test_claude_md_roundtrip(self):
        block = (s.TEMPLATES / "claude-block.md").read_text()
        user = "# My project\n\nOwn rules.\n"
        once = s.claude_md_insert(user, block)
        self.assertEqual(s.claude_md_insert(once, block), once)  # idempotent
        self.assertEqual(s.claude_md_remove(once), user)
        self.assertEqual(s.claude_md_remove(s.claude_md_insert("", block)), "")

    def test_settings_roundtrip_preserves_user(self):
        user = {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}]},
                "permissions": {"allow": ["Bash(npm test)"]}}
        merged = s.settings_merge(json.loads(json.dumps(user)))
        self.assertEqual(len(merged["hooks"]["PreToolUse"]), 2)
        self.assertEqual(s.settings_merge(json.loads(json.dumps(merged))), merged)  # idempotent
        self.assertEqual(s.settings_unmerge(merged), user)
        self.assertEqual(s.settings_unmerge(s.settings_merge({})), {})

    def test_toml_set_keeps_comments(self):
        p = Path(TMP) / "t.toml"
        p.write_text("# keep me\n[coder]\nmodel = \"a/b\"\nmax_turns = 5\n\n[other]\nx = 1\n")
        s.toml_set(p, "coder", "model", "kilo/kilo-auto/free")
        s.toml_set(p, "safety", "free_providers", ["kilo"])
        text = p.read_text()
        self.assertIn("# keep me", text)
        import tomllib
        d = tomllib.loads(text)
        self.assertEqual(d["coder"], {"model": "kilo/kilo-auto/free", "max_turns": 5})
        self.assertEqual(d["safety"]["free_providers"], ["kilo"])
        self.assertEqual(d["other"]["x"], 1)


class Guard(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scrooge-guard-"))
        self.cfg = s.load_config()

    def decide(self, path, env=None, cfg=None):
        return s.guard_decision(self.root, path, cfg or self.cfg, env or {})[0]

    def test_blocks_source_allows_specs(self):
        self.assertFalse(self.decide(str(self.root / "src/app.py")))
        self.assertFalse(self.decide("src/app.py"))
        self.assertTrue(self.decide(str(self.root / ".scrooge/tasks/x.md")))
        self.assertTrue(self.decide(str(self.root / "docs/notes.md")))
        self.assertTrue(self.decide("/somewhere/else/file.py"))  # outside the project

    def test_coder_and_opt_out(self):
        self.assertTrue(self.decide("src/app.py", env={"SCROOGE_ROLE": "coder"}))
        off = s.merge(self.cfg, {"architect": {"enforce_no_edit": False}})
        self.assertTrue(self.decide("src/app.py", cfg=off))

    def test_hook_exit_code(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        payload = json.dumps({"tool_name": "Edit", "cwd": str(self.root),
                              "tool_input": {"file_path": str(self.root / "main.py")}})
        env = {k: v for k, v in os.environ.items() if k != "SCROOGE_ROLE"}
        r = subprocess.run([sys.executable, str(s.HERE / "scrooge.py"), "guard"], input=payload,
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("scrooge delegate", r.stderr)


class Report(unittest.TestCase):
    def test_parse_stream_and_report(self):
        events = [
            {"type": "system", "session_id": "S1"},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": False}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "is_error": True}]}},
            {"type": "result", "result": "CHANGED: a.py\nTESTS: pytest -q passed", "is_error": False, "subtype": "success", "num_turns": 4},
        ]
        res = s.parse_stream(["Starting FCC...\n"] + [json.dumps(e) + "\n" for e in events], io.StringIO())
        self.assertEqual(res["session"], "S1")
        self.assertEqual(res["commands"], [("pytest -q", True), ("npm test", False)])
        res.update(model="kilo/x", seconds=3)
        rep = s.build_report("OK", "T", "abcdef1234567890", [res], " a.py | 2 +-", ["b.py"], s.load_config())
        self.assertIn("✓ pytest -q", rep)
        self.assertIn("✗ npm test", rep)
        self.assertIn("New files: b.py", rep)
        empty = dict(res, commands=[])
        self.assertIn("no tests or commands were executed", s.build_report("OK", "T", "abc", [empty], "", [], s.load_config()))


class Toolkit(unittest.TestCase):
    def test_tools_schema(self):
        tools = s.load_tools()
        need = {"plugin": ("plugin", "marketplace"), "mcp": ("mcp_command",), "hook": ("hook_matcher", "hook_command"), "cli": ()}
        for tid, tool in tools.items():
            for key in ("name", "what", "kind") + need[tool["kind"]]:
                self.assertIn(key, tool, f"{tid} lacks {key}")
        self.assertTrue(set(s.load_config()["tools"]["enabled"]) <= set(tools))

    def test_tool_hooks_merge_and_unmerge(self):
        user = {"enabledPlugins": {"mine@x": True}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}]}}
        hooks = [(s.HOOK_MATCHER, s.HOOK_CMD)] + s.tool_hooks(["rtk", "read-guard", "ponytail"])
        merged = s.settings_merge(json.loads(json.dumps(user)), hooks)
        cmds = [h["hooks"][0]["command"] for h in merged["hooks"]["PreToolUse"]]
        self.assertEqual(cmds, ["mine", "scrooge guard", "rtk hook claude", "scrooge readguard"])
        self.assertEqual(s.settings_unmerge(merged), user)
        self.assertEqual(s.settings_unmerge({"enabledPlugins": {}}), {})  # left by `claude plugin uninstall`

    def test_read_guard(self):
        big = Path(TMP) / "big.txt"
        big.write_text("x\n" * 2000)
        cfg = s.load_config()
        self.assertFalse(s.readguard_decision({"file_path": str(big)}, cfg, {})[0])
        self.assertTrue(s.readguard_decision({"file_path": str(big), "limit": 100}, cfg, {})[0])
        self.assertTrue(s.readguard_decision({"file_path": str(big), "offset": 1500}, cfg, {})[0])
        self.assertTrue(s.readguard_decision({"file_path": str(big)}, cfg, {"SCROOGE_ROLE": "coder"})[0])
        self.assertTrue(s.readguard_decision({"file_path": str(Path(TMP) / "missing.txt")}, cfg, {})[0])
        small = Path(TMP) / "small.py"
        small.write_text("x\n" * 10)
        self.assertTrue(s.readguard_decision({"file_path": str(small)}, cfg, {})[0])


if __name__ == "__main__":
    unittest.main()
