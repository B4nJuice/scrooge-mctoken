"""Unit tests for the safety-critical logic. Run: python3 -m unittest discover tests"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
        self.assertEqual(len(merged["hooks"]["PreToolUse"]), 3)  # user's + edit guard + snapshot guard
        self.assertEqual(len(merged["hooks"]["PostToolUse"]), 1)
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
        hooks = s.GUARD_HOOKS + s.tool_hooks(["rtk", "read-guard", "ponytail"])
        merged = s.settings_merge(json.loads(json.dumps(user)), hooks)
        cmds = [h["hooks"][0]["command"] for h in merged["hooks"]["PreToolUse"]]
        self.assertEqual(cmds, ["mine", "scrooge guard", "scrooge snapguard pre", "rtk hook claude",
                                "scrooge readguard"])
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


class Periods(unittest.TestCase):
    def test_coder_periods_split_by_local_day(self):
        import time
        now = time.mktime((2026, 12, 9, 15, 0, 0, 0, 0, -1))
        ev = lambda days_ago, n: {"ts": now - days_ago * 86400, "status": "OK", "rate_limited": ["m"],
                                  "coder_tokens": {"input": n, "output": 1}}
        hist = [ev(0, 10), ev(3, 100), ev(20, 1000), ev(90, 10000)]
        p = s.coder_periods(hist, since=now - 3600, now=now)
        got = {k: v["coder_tokens_in"] for k, v in p.items()}
        self.assertEqual(got, {"today": 10, "7d": 110, "30d": 1110, "all": 11110, "chat": 10})
        self.assertEqual(p["all"]["runs"], 4)
        self.assertNotIn("chat", s.coder_periods(hist, now=now))

    def test_coder_periods_ignores_paid_events(self):
        import time
        now = time.mktime((2026, 12, 9, 15, 0, 0, 0, 0, -1))
        ev = lambda n, paid: {"ts": now, "status": "OK", "rate_limited": [],
                              "coder_tokens": {"input": n, "output": 1}, "paid": paid}
        hist = [ev(10, False), ev(100, True), ev(1000, False)]
        p = s.coder_periods(hist, now=now)
        # Only free events (10 + 1000 = 1010 input tokens, 2 runs)
        self.assertEqual(p["today"]["coder_tokens_in"], 1010)
        self.assertEqual(p["today"]["runs"], 2)
        self.assertEqual(p["today"]["ok"], 2)


class AdaptiveMode(unittest.TestCase):
    def test_plan_tiers_free_mode(self):
        # mode=free: only free tier allowed
        self.assertEqual(s.plan_tiers("free", "free"), ["free"])
        self.assertEqual(s.plan_tiers("free", "auto"), ["free"])
        with self.assertRaises(s.Fatal) as cm:
            s.plan_tiers("free", "sonnet")
        self.assertIn("adaptive mode", str(cm.exception))
        with self.assertRaises(s.Fatal):
            s.plan_tiers("free", "unknown")

    def test_plan_tiers_adaptive_mode(self):
        # mode=adaptive: all tiers work
        self.assertEqual(s.plan_tiers("adaptive", "free"), ["free"])
        self.assertEqual(s.plan_tiers("adaptive", "sonnet"), ["sonnet"])
        self.assertEqual(s.plan_tiers("adaptive", "auto"), ["free", "sonnet"])
        with self.assertRaises(s.Fatal):
            s.plan_tiers("adaptive", "unknown")

    def test_plan_tiers_unknown_mode(self):
        with self.assertRaises(s.Fatal) as cm:
            s.plan_tiers("unknown", "auto")
        self.assertIn("Unknown mode", str(cm.exception))

    def test_guard_off_matches_mode_commands(self):
        # GUARD_OFF should match scrooge set mode and mode = "adaptive"
        self.assertTrue(s.GUARD_OFF.search('scrooge set mode adaptive'))
        self.assertTrue(s.GUARD_OFF.search('scrooge set mode free'))
        self.assertTrue(s.GUARD_OFF.search('mode = "adaptive"'))
        self.assertTrue(s.GUARD_OFF.search("mode = 'adaptive'"))
        self.assertTrue(s.GUARD_OFF.search('mode="adaptive"'))
        # Original patterns still work
        self.assertTrue(s.GUARD_OFF.search('scrooge set guard off'))
        self.assertTrue(s.GUARD_OFF.search('enforce_no_edit = false'))
        # Non-matching
        self.assertFalse(s.GUARD_OFF.search('scrooge set max-lines 100'))
        self.assertFalse(s.GUARD_OFF.search('mode = "free"'))

    def test_needs_sonnet(self):
        # Sonnet fallback only for QUOTA, ERROR, INCOMPLETE
        self.assertTrue(s.needs_sonnet("QUOTA"))
        self.assertTrue(s.needs_sonnet("ERROR"))
        self.assertTrue(s.needs_sonnet("INCOMPLETE"))
        # Not for OK
        self.assertFalse(s.needs_sonnet("OK"))
        # Not for unknown status
        self.assertFalse(s.needs_sonnet("UNKNOWN"))


class CmdDelegate(unittest.TestCase):
    """Tests for cmd_delegate with mocked run_coder."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scrooge-cmd-"))
        g = lambda *a: subprocess.run(["git", *a], cwd=self.root, check=True, capture_output=True)
        g("init", "-q")
        (self.root / "app.py").write_text("x = 1\n")
        (self.root / ".gitignore").write_text(".scrooge/\n")
        g("add", "-A")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        # Create .scrooge.toml with adaptive mode
        (self.root / ".scrooge.toml").write_text('[coder]\nmode = "adaptive"\n')
        self.env = {k: v for k, v in os.environ.items() if k != "SCROOGE_ROLE"}

    def _make_fake_args(self, fix=None, spec="-", tier="auto", model=None):
        """Create a fake args object like argparse would. Default spec='-' for stdin."""
        from argparse import Namespace
        return Namespace(fix=fix, spec=spec, tier=tier, model=model)

    def _make_result(self, status="OK", paid=False, session="sess1", model="kilo/test", subtype="success", is_error=False, result="done"):
        """Create a mock result dict like run_coder returns."""
        return {
            "result": result,
            "subtype": subtype,
            "is_error": is_error,
            "session": session,
            "model": model,
            "paid": paid,
            "api_error": None,
            "api_status": None,
        }

    def _run_delegate(self, a, stdin_text="test spec"):
        """Run cmd_delegate in the temp git repo with stdin."""
        import scrooge as sc
        old_cwd = os.getcwd()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin_text)
        os.chdir(self.root)
        try:
            sc.cmd_delegate(a)
        finally:
            os.chdir(old_cwd)
            sys.stdin = old_stdin

    @patch("scrooge.run_coder")
    def test_adaptive_auto_free_ok_no_paid(self, mock_run):
        """adaptive+auto with free OK -> no paid call."""
        mock_run.side_effect = [
            self._make_result(status="OK", paid=False, session="sess1"),
        ]
        a = self._make_fake_args(spec="-", tier="auto")
        self._run_delegate(a)
        # Only one call (free), no paid call
        self.assertEqual(mock_run.call_count, 1)
        self.assertFalse(mock_run.call_args.kwargs.get("paid", False))

    @patch("scrooge.run_coder")
    def test_adaptive_auto_free_incomplete_paid_called(self, mock_run):
        """adaptive+auto with free INCOMPLETE -> one paid call with session None."""
        mock_run.side_effect = [
            self._make_result(status="INCOMPLETE", paid=False, session="sess1", is_error=True, subtype="error_max_turns"),
            self._make_result(status="OK", paid=True, session="sess2", model="claude/claude-sonnet-5-5"),
        ]
        a = self._make_fake_args(spec="-", tier="auto")
        self._run_delegate(a)
        # Two calls: free then paid
        self.assertEqual(mock_run.call_count, 2)
        # First call: free
        self.assertFalse(mock_run.call_args_list[0].kwargs.get("paid", False))
        # Second call: paid, session=None (fresh session) - session is 5th positional arg
        self.assertTrue(mock_run.call_args_list[1].kwargs.get("paid", False))
        self.assertIsNone(mock_run.call_args_list[1].args[4])

    @patch("scrooge.run_coder")
    def test_adaptive_sonnet_only_paid_call(self, mock_run):
        """adaptive+sonnet -> only a paid call."""
        mock_run.side_effect = [
            self._make_result(status="OK", paid=True, session="sess1", model="claude/claude-sonnet-5-5"),
        ]
        a = self._make_fake_args(spec="-", tier="sonnet")
        self._run_delegate(a)
        # Only one call, paid
        self.assertEqual(mock_run.call_count, 1)
        self.assertTrue(mock_run.call_args.kwargs.get("paid", False))

    @patch("scrooge.run_coder")
    def test_fix_after_paid_resumes_session(self, mock_run):
        """--fix after a paid last.json -> one paid call with the saved session."""
        # Create last.json with paid=true
        last_file = self.root / ".scrooge" / "last.json"
        last_file.parent.mkdir(parents=True, exist_ok=True)
        last_file.write_text(json.dumps({
            "task": "20261209-120000",
            "base": "abcdef123456",
            "untracked_before": [],
            "session": "saved_sess_123",
            "status": "OK",
            "paid": True
        }))
        mock_run.side_effect = [
            self._make_result(status="OK", paid=True, session="saved_sess_123", model="claude/claude-sonnet-5-5"),
        ]
        a = self._make_fake_args(fix="fix this", tier="auto")
        import scrooge as sc
        old_cwd = os.getcwd()
        os.chdir(self.root)
        try:
            sc.cmd_delegate(a)
        finally:
            os.chdir(old_cwd)
        # One call, paid, with the saved session (session is 5th positional arg)
        self.assertEqual(mock_run.call_count, 1)
        call_args = mock_run.call_args
        self.assertTrue(call_args.kwargs.get("paid", False))
        # session is 5th positional arg (root, prompt, model, cfg, session, ...)
        self.assertEqual(call_args.args[4], "saved_sess_123")

    @patch("scrooge.run_coder")
    def test_fix_after_free_resumes_session(self, mock_run):
        """--fix after a free (paid=false) last.json -> one free run_coder call with the saved session."""
        # Create last.json with paid=false
        last_file = self.root / ".scrooge" / "last.json"
        last_file.parent.mkdir(parents=True, exist_ok=True)
        last_file.write_text(json.dumps({
            "task": "20261209-120000",
            "base": "abcdef123456",
            "untracked_before": [],
            "session": "free_sess_456",
            "status": "OK",
            "paid": False
        }))
        mock_run.side_effect = [
            self._make_result(status="OK", paid=False, session="free_sess_456", model="kilo/test"),
        ]
        a = self._make_fake_args(fix="fix this", tier="auto")
        import scrooge as sc
        old_cwd = os.getcwd()
        os.chdir(self.root)
        try:
            sc.cmd_delegate(a)
        finally:
            os.chdir(old_cwd)
        # One call, free, with the saved session (session is 5th positional arg)
        self.assertEqual(mock_run.call_count, 1)
        call_args = mock_run.call_args
        self.assertFalse(call_args.kwargs.get("paid", True))
        # session is 5th positional arg (root, prompt, model, cfg, session, ...)
        self.assertEqual(call_args.args[4], "free_sess_456")

    def _write_paid_last(self):
        last_file = self.root / ".scrooge" / "last.json"
        last_file.parent.mkdir(parents=True, exist_ok=True)
        last_file.write_text(json.dumps({"task": "20261209-120000", "base": "abcdef123456", "untracked_before": [],
                                         "session": "saved_sess_123", "status": "OK", "paid": True}))

    @patch("scrooge.run_coder")
    def test_fix_after_paid_refused_in_free_mode(self, mock_run):
        """--fix after a paid run, once the user is back in free mode -> refused, nothing run."""
        self._write_paid_last()
        (self.root / ".scrooge.toml").write_text('[coder]\nmode = "free"\n')
        with self.assertRaises(s.Fatal) as cm:
            self._run_delegate(self._make_fake_args(fix="fix this", spec=None, tier="auto"))
        self.assertEqual(cm.exception.code, s.EXIT_USAGE)
        self.assertIn("paid", str(cm.exception))
        mock_run.assert_not_called()

    @patch("scrooge.run_coder")
    def test_fix_after_paid_refused_with_tier_free(self, mock_run):
        """--fix --tier free after a paid run in adaptive mode -> refused, not silently run on Sonnet."""
        self._write_paid_last()
        with self.assertRaises(s.Fatal):
            self._run_delegate(self._make_fake_args(fix="fix this", spec=None, tier="free"))
        mock_run.assert_not_called()


class SnapGuard(unittest.TestCase):
    """Shell and MCP calls: source files the architect changed come back; specs, docs and the coder's work stay."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scrooge-snap-"))
        g = lambda *a: subprocess.run(["git", *a], cwd=self.root, check=True, capture_output=True)
        g("init", "-q")
        (self.root / "app.py").write_text("x = 1\n")
        (self.root / "gone.py").write_text("keep\n")
        (self.root / ".gitignore").write_text(".scrooge/\n")
        g("add", "-A")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        (self.root / "wip.py").write_text("untracked work\n")  # pre-existing untracked work survives too
        self.env = {k: v for k, v in os.environ.items() if k != "SCROOGE_ROLE"}

    def hook(self, phase, command="sed -i s/1/2/ app.py", tid="t1"):
        payload = json.dumps({"tool_name": "Bash", "cwd": str(self.root), "tool_use_id": tid,
                              "tool_input": {"command": command}})
        return subprocess.run([sys.executable, str(s.HERE / "scrooge.py"), "snapguard", phase], input=payload,
                              capture_output=True, text=True, env=self.env)

    def test_shell_edits_are_put_back(self):
        self.assertEqual(self.hook("pre").returncode, 0)
        (self.root / "app.py").write_text("x = 2\n")          # modified
        (self.root / "gone.py").unlink()                       # deleted
        (self.root / "new.py").write_text("hack\n")            # created
        (self.root / "wip.py").write_text("changed\n")         # untracked, modified
        (self.root / "notes.md").write_text("spec\n")          # editable: stays
        r = self.hook("post")
        self.assertEqual(r.returncode, 2)
        self.assertIn("scrooge delegate", r.stderr)
        self.assertEqual((self.root / "app.py").read_text(), "x = 1\n")
        self.assertEqual((self.root / "gone.py").read_text(), "keep\n")
        self.assertEqual((self.root / "wip.py").read_text(), "untracked work\n")
        self.assertFalse((self.root / "new.py").exists())
        self.assertTrue((self.root / "notes.md").exists())

    def test_read_only_call_and_delegation_pass(self):
        self.hook("pre", "ls")
        self.assertEqual(self.hook("post", "ls").returncode, 0)
        self.hook("pre", "scrooge delegate x.md", tid="t2")
        (self.root / ".scrooge").mkdir(exist_ok=True)
        (self.root / ".scrooge" / "live.json").write_text('{"state": "done"}')
        (self.root / "app.py").write_text("coder work\n")
        self.assertEqual(self.hook("post", "scrooge delegate x.md", tid="t2").returncode, 0)
        self.assertEqual((self.root / "app.py").read_text(), "coder work\n")

    def test_architect_cannot_turn_the_guard_off(self):
        self.assertEqual(self.hook("pre", "scrooge set guard off").returncode, 2)
        self.assertEqual(self.hook("pre", "echo 'enforce_no_edit = false' >> .scrooge.toml").returncode, 2)
