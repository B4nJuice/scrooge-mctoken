#!/usr/bin/env python3
"""Scrooge McToken: Claude Code architects, a free cloud model codes, Claude reviews.

Single-file CLI, standard library only (Python 3.11+).
"""
from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.1.0"
HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates"
IS_WIN = os.name == "nt"
MARK_START, MARK_END = "<!-- scrooge:start -->", "<!-- scrooge:end -->"
# (event, matcher, command). Edit tools are blocked outright; anything that can run code (shell, MCP tools)
# is wrapped in a snapshot so source files it changes are put back.
SNAP_MATCHER = "Bash|PowerShell|mcp__.*"
GUARD_HOOKS = [("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit", "scrooge guard"),
               ("PreToolUse", SNAP_MATCHER, "scrooge snapguard pre"),
               ("PostToolUse", SNAP_MATCHER, "scrooge snapguard post")]
PERMS = ["Bash(scrooge delegate:*)", "Bash(scrooge last:*)", "Bash(scrooge health:*)"]
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_QUOTA = 0, 1, 2, 3
MODEL_KEYS = ("MODEL", "MODEL_FABLE", "MODEL_OPUS", "MODEL_SONNET", "MODEL_HAIKU", "MODEL_FALLBACKS")
REF_RE = re.compile(r"([a-z0-9_]+/[^\s,\"'\]\}]+)")
PROVIDER_FAIL_RE = re.compile(
    r"rate.?limit|quota|\b429\b|\b503\b|\b529\b|overloaded|unavailable|too many requests|exhausted|ECONNREFUSED|connection",
    re.I,
)


def _config_dir() -> Path:
    if env := os.environ.get("SCROOGE_CONFIG_DIR"):
        return Path(env)
    if IS_WIN:
        return Path(os.environ.get("APPDATA", Path.home())) / "scrooge-mctoken"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "scrooge-mctoken"


CONFIG_DIR = _config_dir()
CONFIG_FILE = CONFIG_DIR / "config.toml"
CODER_HOME = CONFIG_DIR / "coder-home"
HISTORY = CONFIG_DIR / "history.jsonl"  # one line per delegation: status, model, rate limits, coder tokens
PROJECTS_FILE = CONFIG_DIR / "projects.txt"  # installed projects, so the global uninstaller can list them
FCC_ENV = Path(os.environ.get("SCROOGE_FCC_ENV", Path.home() / ".fcc" / ".env"))
FCC_URL = os.environ.get("SCROOGE_FCC_URL", "http://127.0.0.1:8082")

# ---------------------------------------------------------------- output

COLOR = sys.stdout.isatty() or os.environ.get("SCROOGE_COLOR") == "1"


def paint(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if COLOR else s


def ok(s: str) -> None:
    print(paint("32", "✓"), s)


def bad(s: str) -> None:
    print(paint("31", "✗"), s)


def warn(s: str) -> None:
    print(paint("33", "!"), s)


def head(s: str) -> None:
    print(paint("1", s))


class Fatal(Exception):
    def __init__(self, msg: str, code: int = EXIT_USAGE):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- config

def load_toml(p: Path) -> dict:
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as e:
        raise Fatal(f"{p}: invalid TOML: {e}")


def merge(a: dict, b: dict) -> dict:
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in a.items()}
    for k, v in b.items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip() if r.returncode == 0 else ""


def project_root(start: Path | None = None) -> Path | None:
    out = git(start or Path.cwd(), "rev-parse", "--show-toplevel")
    return Path(out) if out else None


def load_config(root: Path | None = None) -> dict:
    cfg = merge(load_toml(HERE / "default.toml"), load_toml(CONFIG_FILE))
    return merge(cfg, load_toml(root / ".scrooge.toml")) if root else cfg


def provider_table(cfg: dict) -> dict:
    """providers.toml plus any [providers.<id>] tables the user added in config."""
    return merge(load_toml(HERE / "providers.toml"), cfg.get("providers", {}))


def toml_set(path: Path, section: str, key: str, value) -> None:
    """Set one key in a TOML file, keeping comments and everything else intact."""
    line = f"{key} = {json.dumps(value)}"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    start = next((i for i, l in enumerate(lines) if l.strip() == f"[{section}]"), None)
    if start is None:
        lines += ["", f"[{section}]", line] if lines else [f"[{section}]", line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        hit = next((i for i in range(start + 1, end) if re.match(rf"\s*{re.escape(key)}\s*=", lines[i])), None)
        if hit is None:
            lines.insert(start + 1, line)
        else:
            lines[hit] = line
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- FCC env + safety

def read_env(p: Path) -> dict:
    out = {}
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    for l in text.splitlines():
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1)
            out[k.strip()] = v.strip().strip("\"'")
    return out


def set_env(p: Path, key: str, value: str) -> None:
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    lines = [l for l in lines if not re.match(rf"\s*{re.escape(key)}\s*=", l)] + [f"{key}={value}"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not IS_WIN:
        p.chmod(0o600)


def chain(cfg: dict) -> list[str]:
    c = cfg["coder"]
    return list(dict.fromkeys([c["model"], *c.get("fallbacks", [])]))


def plan_tiers(mode: str, tier: str) -> list[str]:
    """Return the list of model tiers to try: "free", "sonnet", or both.
    Raises Fatal for invalid combinations."""
    if mode == "free":
        if tier == "sonnet":
            raise Fatal("Sonnet needs adaptive mode: the user runs `scrooge set mode adaptive`")
        if tier not in ("free", "auto"):
            raise Fatal(f"Unknown tier: {tier!r} (free, sonnet, auto)")
        return ["free"]
    if mode == "adaptive":
        if tier == "free":
            return ["free"]
        if tier == "sonnet":
            return ["sonnet"]
        if tier == "auto":
            return ["free", "sonnet"]
        raise Fatal(f"Unknown tier: {tier!r} (free, sonnet, auto)")
    raise Fatal(f"Unknown mode: {mode!r} (free, adaptive)")


def needs_sonnet(status: str) -> bool:
    """Return True if Sonnet fallback should be attempted after a free run."""
    return status in ("QUOTA", "ERROR", "INCOMPLETE")


def is_free(ref: str, cfg: dict, prov: dict | None = None) -> bool:
    prov = prov if prov is not None else provider_table(cfg)
    p, _, model = ref.partition("/")
    if not model or p not in cfg["safety"]["free_providers"]:
        return False
    pattern = prov.get(p, {}).get("free_model_pattern")
    return bool(pattern) and re.search(pattern, model) is not None


def safety_problems(cfg: dict) -> list[str]:
    probs = []
    if cfg["safety"].get("allow_paid_fallback") is not False:
        probs.append("[safety] allow_paid_fallback must be false: Scrooge never uses paid models.")
    prov = provider_table(cfg)
    for ref in chain(cfg):
        if not is_free(ref, cfg, prov):
            probs.append(f"coder model {ref!r} is not a free model on the allowlist")
    env = read_env(FCC_ENV)
    for k in MODEL_KEYS:
        for ref in REF_RE.findall(env.get(k, "")):
            if not is_free(ref, cfg, prov):
                probs.append(f"{FCC_ENV}: {k} points at {ref!r}, which is not on the free allowlist")
    if (CODER_HOME / ".credentials.json").exists():
        probs.append(f"{CODER_HOME / '.credentials.json'} exists: the coder must hold no Anthropic credentials. Delete it.")
    return probs


# ---------------------------------------------------------------- proxy

def fcc_bin(name: str) -> str | None:
    return shutil.which(name)


def proxy_up() -> bool:
    try:
        urllib.request.urlopen(FCC_URL + "/health", timeout=3)
        return True
    except Exception:
        return False


def ensure_proxy() -> bool:
    if proxy_up():
        return True
    exe = fcc_bin("fcc-server")
    if not exe:
        return False
    kw = {"creationflags": 0x00000008 | 0x00000200} if IS_WIN else {"start_new_session": True}
    subprocess.Popen([exe], env={**os.environ, "FCC_OPEN_BROWSER": "false"}, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    for _ in range(60):
        time.sleep(1)
        if proxy_up():
            return True
    return False


def proxy_stop() -> None:
    if IS_WIN:
        subprocess.run(["taskkill", "/F", "/IM", "fcc-server.exe"], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", "bin/fcc-server"], capture_output=True)


def ping(model: str) -> tuple[bool, str]:
    body = json.dumps({"model": model, "max_tokens": 64,
                       "messages": [{"role": "user", "content": "Reply with the word pong."}]}).encode()
    req = urllib.request.Request(FCC_URL + "/v1/messages", data=body,
                                 headers={"content-type": "application/json", "anthropic-version": "2023-06-01"})
    t = time.time()
    try:
        urllib.request.urlopen(req, timeout=180).read()
        return True, f"{time.time() - t:.1f}s"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read()[:300].decode(errors='replace')}"
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------- coder run

def coder_env() -> dict:
    drop = ("ANTHROPIC_", "CLAUDE_CODE_USE_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop) and k != "CLAUDECODE"}
    env.update(CLAUDE_CONFIG_DIR=str(CODER_HOME), SCROOGE_ROLE="coder", FCC_OPEN_BROWSER="false")
    return env


def paid_coder_env() -> dict:
    """Environment for paid Claude runs: user's login (keep ANTHROPIC_*), no proxy, no FCC env."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    env.update(SCROOGE_ROLE="coder")
    return env


def parse_stream(lines, log, on_update=None) -> dict:
    """Read Claude Code stream-json events; keep only what the report needs."""
    res: dict = {"commands": [], "result": None, "session": None, "other": [], "steps": 0}
    pending: dict[str, str] = {}
    for line in lines:
        log.write(line)
        if not line.startswith("{"):
            res["other"].append(line.rstrip())
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        res["session"] = ev.get("session_id") or res["session"]
        content = (ev.get("message") or {}).get("content")
        if not isinstance(content, list):
            content = []
        if ev.get("type") == "assistant":
            res["steps"] += 1
            for it in content:
                if it.get("type") == "tool_use" and it.get("name") == "Bash":
                    pending[it.get("id")] = (it.get("input") or {}).get("command", "")
        elif ev.get("type") == "user":
            for it in content:
                if isinstance(it, dict) and it.get("type") == "tool_result" and it.get("tool_use_id") in pending:
                    res["commands"].append((pending.pop(it["tool_use_id"]), not it.get("is_error")))
        elif ev.get("type") == "result":
            res.update(result=ev.get("result") or "", is_error=ev.get("is_error"), subtype=ev.get("subtype"),
                       turns=ev.get("num_turns", 0), api_error=ev.get("api_error"),
                       api_status=ev.get("api_error_status"), terminal=ev.get("terminal_reason"))
            u = ev.get("usage") or {}
            res["tokens"] = {"input": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                             + (u.get("cache_creation_input_tokens") or 0), "output": u.get("output_tokens") or 0}
        if on_update and ev.get("type") in ("assistant", "user", "result"):
            on_update(res)
    return res


def write_live(path: Path | None, **data) -> None:
    if path:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)  # atomic: the panel never reads half a file


def run_coder(root: Path, prompt: str, model: str, cfg: dict, session: str | None, log_path: Path,
              live: Path | None = None, task: str = "", paid: bool = False) -> dict:
    c = cfg["coder"]
    paid_model = cfg["coder"].get("paid_model", "claude-sonnet-5-5")

    # Shared flags for BOTH free and paid runs (including --append-system-prompt)
    shared = [
        "-p", "--output-format", "stream-json", "--verbose",
        "--permission-mode", "acceptEdits", "--max-turns", str(c["max_turns"]),
        "--append-system-prompt", (TEMPLATES / "coder-prompt.md").read_text(encoding="utf-8"),
    ]
    if c.get("allowed_tools"):
        shared += ["--allowedTools", ",".join(c["allowed_tools"])]
    if c.get("disallowed_tools"):
        shared += ["--disallowedTools", ",".join(c["disallowed_tools"])]
    if session:
        shared += ["--resume", session]

    if paid:
        exe = shutil.which("claude")
        if not exe:
            raise Fatal("claude not found. Install Claude Code: npm install -g @anthropic-ai/claude-code")
        cmd = [exe, *shared, "--model", paid_model]
        env = paid_coder_env()
        display_model = f"claude/{paid_model}"
    else:
        exe = fcc_bin("fcc-claude")
        if not exe:
            raise Fatal("fcc-claude not found. Install free-claude-code: uv tool install free-claude-code")
        CODER_HOME.mkdir(parents=True, exist_ok=True)
        cmd = [exe, *shared, "--model", model]
        env = coder_env()
        display_model = model

    started = time.time()
    proc = subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    timer = threading.Timer(c["timeout_minutes"] * 60, proc.kill)
    timer.start()
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
        def update(r: dict) -> None:
            write_live(live, state="running", task=task, model=display_model, started=started, steps=r["steps"],
                       commands=[[c[:120], p] for c, p in r["commands"][-8:]])
        update({"steps": 0, "commands": []})
        with open(log_path, "a", encoding="utf-8") as log:
            res = parse_stream(proc.stdout, log, update)
        proc.wait()
    finally:
        timer.cancel()
    res.update(exit=proc.returncode, seconds=round(time.time() - started), model=display_model)
    res["session"] = res["session"] or session
    res["paid"] = paid
    return res


def run_free_chain(root: Path, prompt: str, models: list[str], cfg: dict, session: str | None,
                   log_path: Path, live: Path | None, task: str) -> tuple[list[dict], str, str | None]:
    """Run the free model chain. Returns (attempts, final_status, final_session)."""
    attempts = []
    status = "QUOTA"
    for model in models:
        res = run_coder(root, prompt, model, cfg, session, log_path, live, task, paid=False)
        attempts.append(res)
        session = res["session"]
        if res.get("result") is None:
            status = "ERROR"
            break
        if provider_failure(res):
            prompt = ("Continue the task from where you stopped "
                      "(the previous model became unavailable).") if session else prompt
            continue
        status = "OK" if not res.get("is_error") and res.get("subtype") == "success" else "INCOMPLETE"
        break
    return attempts, status, session


def provider_failure(res: dict) -> bool:
    if not res.get("is_error"):
        return False
    return bool(res.get("api_error") or res.get("api_status")) or bool(PROVIDER_FAIL_RE.search(res.get("result") or ""))


def untracked(root: Path) -> list[str]:
    out = git(root, "ls-files", "--others", "--exclude-standard")
    return [f for f in out.splitlines() if f and not f.startswith(".scrooge/") and "__pycache__/" not in f]


def git_base(root: Path) -> str:
    """A commit capturing the working tree before the coder runs (tracked files)."""
    snap = git(root, "stash", "create")
    if snap:
        git(root, "update-ref", "refs/scrooge/base", snap)  # keep it from being garbage-collected
        return snap
    return git(root, "rev-parse", "--verify", "-q", "HEAD") or EMPTY_TREE


def build_report(status: str, task: str, base: str, attempts: list[dict], diffstat: str, new_files: list[str],
                 cfg: dict) -> str:
    r = cfg["report"]
    last = attempts[-1] if attempts else {}
    secs = sum(a.get("seconds", 0) for a in attempts)
    out = [f"## Scrooge report: {status}",
           f"task {task} · model {last.get('model', '-')} · {last.get('turns', 0)} turns · {secs}s · base {base[:12]}"]
    if len(attempts) > 1:
        out.append("attempts: " + " → ".join(
            f"{a['model']} ({'unavailable' if provider_failure(a) else 'ran'})" for a in attempts))
    if status == "QUOTA":
        any_paid = any(a.get("paid") for a in attempts)
        if any_paid:
            out += ["", "Every model, Sonnet included, is unavailable or rate-limited. Stopped.",
                    "Do NOT implement the task yourself: tell the user."]
        else:
            out += ["", "Every free model in the chain is rate-limited or unavailable. Stopped.",
                    "No paid fallback was attempted. Wait, add a key (`scrooge key nvidia_nim`), or `scrooge switch` model.",
                    "Do NOT implement the task yourself: tell the user."]
    summary = (last.get("result") or "").strip()
    if status == "ERROR":
        summary = summary or "\n".join(last.get("other", [])[-10:]) or "The coder exited without a result."
    lines = summary.splitlines()
    if len(lines) > r["max_summary_lines"]:
        lines = lines[: r["max_summary_lines"]] + [f"[... {len(lines) - r['max_summary_lines']} more lines in the log]"]
    out += ["", "### Coder summary", *(lines or ["(none)"])]
    cmds = [c for a in attempts for c in a.get("commands", [])]
    out += ["", "### Commands the coder actually ran"]
    if not cmds:
        out.append("(none) - no tests or commands were executed")
    for cmd, passed in cmds[-r["max_commands"]:]:
        one = " ".join(cmd.split())
        out.append(f"{'✓' if passed else '✗'} {one[:140]}{'…' if len(one) > 140 else ''}")
    if len(cmds) > r["max_commands"]:
        out.append(f"({len(cmds) - r['max_commands']} earlier commands omitted)")
    out += ["", f"### Changes vs base {base[:12]}", diffstat or "(no changes to tracked files)"]
    if new_files:
        out.append("New files: " + ", ".join(new_files[:30]) + (" …" if len(new_files) > 30 else ""))
    out += ["", f"Review: git diff {base[:12]} -- <path>    Fix: scrooge delegate --fix \"...\""]
    return "\n".join(out)


def cmd_delegate(a) -> int:
    root = project_root()
    if not root:
        raise Fatal("Not inside a git repository. Run `git init` first: Scrooge reviews work through git diffs.")
    cfg = load_config(root)
    if probs := safety_problems(cfg):
        raise Fatal("Refusing to run, safety check failed:\n  - " + "\n  - ".join(probs))
    sd = root / ".scrooge"
    for d in ("reports", "logs", "tasks"):
        (sd / d).mkdir(parents=True, exist_ok=True)
    last_file = sd / "last.json"
    mode = cfg["coder"].get("mode", "free")
    tiers = plan_tiers(mode, a.tier)
    paid_model = cfg["coder"].get("paid_model", "claude-sonnet-5-5")

    # Default models for free tier; --model overrides in non-fix path
    models = chain(cfg)

    if a.fix:
        if not last_file.exists():
            raise Fatal("No previous task to fix. Run `scrooge delegate <spec>` first.")
        last = json.loads(last_file.read_text(encoding="utf-8"))
        task, base, before, session = last["task"], last["base"], set(last["untracked_before"]), last.get("session")
        last_paid = last.get("paid", False)
        prompt = (f"The architect reviewed your changes and asks for these corrections:\n\n{a.fix}\n\n"
                  "Apply them, rerun the relevant tests, and reply in the same short format.")
        # Determine which tier to run for --fix
        if last_paid:
            # A paid session can only be resumed on Sonnet: only when the current mode and tier still allow it.
            if "sonnet" not in tiers:
                raise Fatal(f"The last task ran on paid Sonnet, but paid runs are not allowed now (mode {mode!r}, "
                            f"--tier {a.tier}). Nothing was run. Delegate a new spec to the free coder, or ask the "
                            "user to run `scrooge set mode adaptive`.")
            runs = ["sonnet"]  # paid fix: resume saved session
        else:
            runs = ["free"]    # free fix: free tier only
    else:
        if not a.spec:
            raise Fatal("Give a spec file, `-` for stdin, or --fix \"...\".")
        spec = sys.stdin.read() if a.spec == "-" else Path(a.spec).read_text(encoding="utf-8")
        if not spec.strip():
            raise Fatal("The spec is empty.")
        task, base, before, session = time.strftime("%Y%m%d-%H%M%S"), git_base(root), set(untracked(root)), None
        prompt = spec

        # If --model is specified, it overrides the free chain (only allowed in free tier)
        if a.model:
            if not is_free(a.model, cfg):
                raise Fatal(f"{a.model!r} is not a free model on the allowlist.")
            models = [a.model]
        # else: models already = chain(cfg)

        runs = tiers  # for first run: free, sonnet, or both

    log_path = sd / "logs" / f"{task}.jsonl"
    attempts, status = [], "QUOTA"
    original_prompt = prompt
    sonnet_prefix = ("A previous attempt by another model may have left partial changes: "
                     "check `git diff` first and finish or fix them.\n\n")

    for tier in runs:
        if tier == "sonnet" and attempts and not needs_sonnet(status):
            break  # free tier succeeded, skip Sonnet

        if tier == "free":
            att, status, session = run_free_chain(root, prompt, models, cfg, session, log_path, sd / "live.json", task)
            attempts += att
        else:  # tier == "sonnet"
            if attempts:
                # Fallback after free: fresh session, no resume, with prefix
                session, prompt = None, sonnet_prefix + original_prompt
            res = run_coder(root, prompt, paid_model, cfg, session, log_path, sd / "live.json", task, paid=True)
            attempts.append(res)
            session = res["session"]
            if res.get("result") is None:
                status = "ERROR"
            elif provider_failure(res):
                status = "QUOTA"
            else:
                status = "OK" if not res.get("is_error") and res.get("subtype") == "success" else "INCOMPLETE"

    diffstat = git(root, "diff", "--stat", base)
    new_files = [f for f in untracked(root) if f not in before]
    report = build_report(status, task, base, attempts, diffstat, new_files, cfg)
    (sd / "reports" / f"{task}.md").write_text(report + "\n", encoding="utf-8")
    last_paid = attempts[-1].get("paid", False) if attempts else False
    last_file.write_text(json.dumps({"task": task, "base": base, "untracked_before": sorted(before),
                                     "session": session, "status": status, "paid": last_paid}, indent=1),
                         encoding="utf-8")
    tokens = {k: sum((x.get("tokens") or {}).get(k, 0) for x in attempts) for k in ("input", "output")}
    event = {"ts": time.time(), "project": str(root), "task": task, "status": status,
             "model": attempts[-1]["model"] if attempts else None, "fix": bool(a.fix),
             "rate_limited": [x["model"] for x in attempts if provider_failure(x)],
             "seconds": sum(x.get("seconds", 0) for x in attempts), "coder_tokens": tokens, "paid": last_paid}
    write_live(sd / "live.json", state="done", **{k: v for k, v in event.items() if k != "ts"}, finished=event["ts"])
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")
    print(report)
    return {"OK": EXIT_OK, "QUOTA": EXIT_QUOTA}.get(status, EXIT_FAIL)


def cmd_last(a) -> int:
    root = project_root() or Path.cwd()
    reports = sorted((root / ".scrooge" / "reports").glob("*.md"))
    if not reports:
        raise Fatal("No report yet.", EXIT_FAIL)
    print(reports[-1].read_text(encoding="utf-8"), end="")
    return EXIT_OK


# ---------------------------------------------------------------- guard hook

def is_editable(rel: str, cfg: dict) -> bool:
    return rel.startswith(".scrooge/") or any(fnmatch.fnmatch(rel, g) for g in cfg["architect"].get("editable_globs", []))


def guard_decision(root: Path | None, file_path: str, cfg: dict, env: dict) -> tuple[bool, str]:
    if env.get("SCROOGE_ROLE") == "coder" or not cfg["architect"].get("enforce_no_edit", True):
        return True, ""
    if not root or not file_path:
        return True, ""
    p = Path(file_path)
    p = p if p.is_absolute() else root / p
    try:
        rel = p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return True, ""  # outside the project: not ours to police
    if is_editable(rel, cfg):
        return True, ""
    return False, (f"Scrooge McToken: the architect does not edit source files ({rel}). "
                   "Write a spec in .scrooge/tasks/ and run `scrooge delegate <spec>`, or "
                   "`scrooge delegate --fix \"...\"` for corrections. Only if the user explicitly asks for a direct "
                   "edit, set `[architect] enforce_no_edit = false` in .scrooge.toml.")


def cmd_guard(a) -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return EXIT_OK
    ti = data.get("tool_input") or {}
    cwd = Path(data.get("cwd") or os.getcwd())
    root = project_root(cwd)
    allowed, msg = guard_decision(root, ti.get("file_path") or ti.get("notebook_path") or "",
                                  load_config(root), dict(os.environ))
    if not allowed:
        print(msg, file=sys.stderr)
        return 2  # exit 2 = block the tool call and show the reason to Claude
    return EXIT_OK


GUARD_OFF = re.compile(r"scrooge\s+set\s+guard\s+off|scrooge\s+set\s+mode|enforce_no_edit\s*=\s*false|mode\s*=\s*[\"']adaptive[\"']", re.I)


def tree_snapshot(root: Path) -> str:
    """The working tree (tracked and untracked, ignored files left out) as a git tree id. The real index is untouched."""
    # shortcut: hashes every untracked, non-ignored file; a repo with big unignored build output gets slow calls.
    # copy2 preserves mtime so git's racy-entry check works; copyfile would give a fresh mtime and skip re-stat.
    with tempfile.TemporaryDirectory() as d:
        idx = Path(d) / "index"
        real = root / git(root, "rev-parse", "--git-path", "index")
        if real.is_file():
            shutil.copy2(real, idx)  # keep index mtime so git re-checks racy entries on same-size, same-second edits
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        run = lambda *args: subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True)
        if run("add", "-A").returncode:
            return ""
        r = run("write-tree")
        return r.stdout.strip() if r.returncode == 0 else ""


def snap_changes(root: Path, before: str, after: str, cfg: dict) -> list[tuple[str, str]]:
    """(status, path) of the source files that differ between two snapshots; editable paths left out."""
    out = git(root, "diff", "--no-renames", "--name-status", before, after)
    rows = [l.split("\t", 1) for l in out.splitlines() if "\t" in l]
    return [(st, path) for st, path in rows if not is_editable(path, cfg)]


def snap_restore(root: Path, before: str, changes: list[tuple[str, str]]) -> None:
    """Put every changed path back as it was in `before`: files it created go, the rest come back."""
    added = [path for st, path in changes if st == "A"]
    back = [path for st, path in changes if st != "A"]
    for path in added:
        (root / path).unlink(missing_ok=True)
    if back:
        subprocess.run(["git", "restore", f"--source={before}", "--worktree", "--", *back], cwd=root,
                       capture_output=True)


def delegation_seen(root: Path, since: float) -> bool:
    """True when a `scrooge delegate` ran during the call: the free coder's edits are not Claude's."""
    live = root / ".scrooge" / "live.json"
    try:
        return live.stat().st_mtime >= since or json.loads(live.read_text(encoding="utf-8")).get("state") == "running"
    except (OSError, ValueError):
        return False


def cmd_snapguard(a) -> int:
    """PreToolUse/PostToolUse around shell and MCP calls: source files the architect changed are restored."""
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return EXIT_OK
    if os.environ.get("SCROOGE_ROLE") == "coder":
        return EXIT_OK
    root = project_root(Path(data.get("cwd") or os.getcwd()))
    if not root:
        return EXIT_OK
    snap = root / ".scrooge" / "snap" / (re.sub(r"[^\w-]", "_", data.get("tool_use_id") or "call") + ".json")
    if a.phase == "pre":
        cfg = load_config(root)
        if not cfg["architect"].get("enforce_no_edit", True):
            return EXIT_OK
        if GUARD_OFF.search(json.dumps(data.get("tool_input") or {})):
            print("Scrooge McToken: the architect may not turn the edit guard off. Only the user can "
                  "(/scrooge-guard off, or `! scrooge set guard off`).", file=sys.stderr)
            return 2
        tree = tree_snapshot(root)
        if tree:
            snap.parent.mkdir(parents=True, exist_ok=True)
            snap.write_text(json.dumps({"tree": tree, "ts": time.time(), "head": git(root, "rev-parse", "HEAD")}),
                            encoding="utf-8")
        return EXIT_OK
    try:
        rec = json.loads(snap.read_text(encoding="utf-8"))
        snap.unlink()
    except (OSError, ValueError):
        return EXIT_OK  # no snapshot: guard off when the call started, or not a git project
    if delegation_seen(root, rec["ts"]) or git(root, "rev-parse", "HEAD") != rec["head"]:
        return EXIT_OK  # the coder worked, or git moved HEAD (checkout, pull, commit): not a hand edit
    changes = snap_changes(root, rec["tree"], tree_snapshot(root), load_config(root))
    if not changes:
        return EXIT_OK
    snap_restore(root, rec["tree"], changes)
    paths = ", ".join(path for _, path in changes[:8]) + (" …" if len(changes) > 8 else "")
    print(f"Scrooge McToken: that call changed source files ({paths}); they were put back. The architect does not "
          "write code, by any route (Edit, shell redirects, sed -i, scripts, MCP tools). Write a spec in "
          ".scrooge/tasks/ and run `scrooge delegate <spec>`, or `scrooge delegate --fix \"...\"`.", file=sys.stderr)
    return 2


# ---------------------------------------------------------------- project install

def claude_md_insert(text: str, block: str) -> str:
    if MARK_START in text and MARK_END in text:
        pre, rest = text.split(MARK_START, 1)
        post = rest.split(MARK_END, 1)[1]
        return pre + block.strip() + post
    return (text.rstrip() + "\n\n" if text.strip() else "") + block.strip() + "\n"


def claude_md_remove(text: str) -> str:
    if MARK_START not in text or MARK_END not in text:
        return text
    pre, rest = text.split(MARK_START, 1)
    post = rest.split(MARK_END, 1)[1]
    return (pre.rstrip() + "\n" + post.lstrip()).strip() + "\n" if (pre + post).strip() else ""


def _hook_cmds(h: dict) -> set[str]:
    return {x.get("command") for x in h.get("hooks", [])}


def settings_merge(s: dict, hooks: list[tuple[str, str, str]] | None = None, perms: list[str] | None = None) -> dict:
    """Add our (event, matcher, command) hooks and allow rules to a settings dict, keeping everything else."""
    hooks = GUARD_HOOKS if hooks is None else hooks
    s.setdefault("hooks", {})
    for event, matcher, cmd in hooks:
        lst = s["hooks"].setdefault(event, [])
        if not any(cmd in _hook_cmds(h) for h in lst):
            lst.append({"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]})
    if not s["hooks"]:
        del s["hooks"]
    perms = PERMS if perms is None else perms
    if perms:
        allow = s.setdefault("permissions", {}).setdefault("allow", [])
        allow += [p for p in perms if p not in allow]
    return s


def settings_unmerge(s: dict, cmds: set[str] | None = None, perms: list[str] | None = None) -> dict:
    """Remove exactly the hooks (by command) and allow rules Scrooge added."""
    cmds = {c for *_, c in GUARD_HOOKS} | {t.get("hook_command") for t in load_tools().values()
                                            if t.get("hook_command")} if cmds is None else cmds
    perms = PERMS if perms is None else perms
    hooks = s.get("hooks", {})
    for event in list(hooks):
        hooks[event] = [h for h in hooks[event] if not _hook_cmds(h) & cmds]
        if not hooks[event]:
            del hooks[event]
    if "hooks" in s and not s["hooks"]:
        del s["hooks"]
    allow = s.get("permissions", {}).get("allow")
    if allow is not None:
        s["permissions"]["allow"] = [p for p in allow if p not in perms]
        if not s["permissions"]["allow"]:
            del s["permissions"]["allow"]
    if "permissions" in s and not s["permissions"]:
        del s["permissions"]
    if s.get("enabledPlugins") == {}:  # left behind by `claude plugin uninstall`
        del s["enabledPlugins"]
    return s


# ---------------------------------------------------------------- toolkit (tools.toml)

def load_tools() -> dict:
    return load_toml(HERE / "tools.toml")


def enabled_tools(cfg: dict) -> list[str]:
    tools = load_tools()
    wanted = cfg.get("tools", {}).get("enabled", list(tools))
    return [t for t in wanted if t in tools]


def claude_cli(*args: str, cwd: Path | None = None) -> tuple[bool, str]:
    exe = shutil.which("claude")
    if not exe:
        return False, "claude not found"
    r = subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, timeout=600)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def bin_dir() -> Path:
    return Path.home() / ".local" / "bin"


def install_obscura(url_tpl: str) -> None:
    """Download Obscura's release binary into ~/.local/bin (the project's documented install)."""
    import platform
    import tarfile
    import zipfile
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower())
    osname = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    if not arch or not osname or (osname == "windows" and arch != "x86_64"):
        raise Fatal(f"No Obscura build for {sys.platform}/{platform.machine()}.")
    url = url_tpl.format(arch=arch, os=osname, ext="zip" if osname == "windows" else "tar.gz")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / url.rsplit("/", 1)[1]
        urllib.request.urlretrieve(url, archive)
        exe_name = "obscura.exe" if IS_WIN else "obscura"
        if archive.suffix == ".zip":
            zipfile.ZipFile(archive).extractall(tmp)
        else:
            with tarfile.open(archive) as tf:
                tf.extractall(tmp, filter="data")
        found = next(Path(tmp).rglob(exe_name), None)
        if not found:
            raise Fatal(f"{exe_name} not found in {url}")
        bin_dir().mkdir(parents=True, exist_ok=True)
        dest = bin_dir() / exe_name
        shutil.copyfile(found, dest)
        dest.chmod(0o755)


def ensure_needs(tid: str, tool: dict, do_install: bool) -> str | None:
    """Install missing prerequisites when we know how. Returns a problem, or None."""
    for need in tool.get("needs", []):
        if shutil.which(need) or (bin_dir() / need).exists():
            continue
        if need == "node":
            return "needs Node.js (npx) on PATH: https://nodejs.org"
        if not do_install:
            return f"{need} is not installed"
        print(f"  installing {need}...")
        try:
            if tool.get("release"):
                install_obscura(tool["release"])
            elif IS_WIN and tool.get("install_win"):
                subprocess.run(tool["install_win"], shell=True, check=True)
            elif tool.get("install_sh"):
                subprocess.run(tool["install_sh"], shell=True, check=True)
            else:
                return f"{need} is missing and Scrooge has no installer for it"
        except (subprocess.CalledProcessError, OSError, urllib.error.URLError) as e:
            return f"installing {need} failed: {e}"
    return None


def apply_tool(tid: str, tool: dict, scope: str, base: Path) -> tuple[bool, str]:
    """Enable one tool at scope 'project' (base = repo root) or 'user' (base = home). Hooks are merged by the caller."""
    kind = tool["kind"]
    if kind == "plugin":
        market = tool["marketplace"].replace("{toolkit}", str(HERE))
        good, out = claude_cli("plugin", "install", tool["plugin"], "--marketplace", market,
                               "--scope", scope, cwd=base)
        if not good and "already installed" not in out.lower():
            first_error = next((l for l in out.splitlines() if "✘" in l or "error" in l.lower()), out[-200:])
            return False, first_error.strip()[:200] or "plugin install failed"
    elif kind == "mcp":
        good, out = claude_cli("mcp", "add", "-s", scope, tid, "--", tool["mcp_command"], *tool.get("mcp_args", []),
                               cwd=base)
        if not good and "already exists" not in out:
            return False, out.splitlines()[-1] if out else "mcp add failed"
    if tool.get("skill_url"):
        skill = base / ".claude" / "skills" / tid / "SKILL.md"
        try:
            skill.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(tool["skill_url"], skill)
        except (OSError, urllib.error.URLError) as e:
            return False, f"skill download failed: {e}"
    return True, ""


def remove_tool(tid: str, tool: dict, scope: str, base: Path) -> None:
    if tool["kind"] == "plugin":
        claude_cli("plugin", "uninstall", tool["plugin"], "--scope", scope, cwd=base)
    elif tool["kind"] == "mcp":
        claude_cli("mcp", "remove", "-s", scope, tid, cwd=base)
    if tool.get("skill_url"):
        shutil.rmtree(base / ".claude" / "skills" / tid, ignore_errors=True)


def tool_hooks(ids: list[str]) -> list[tuple[str, str, str]]:
    tools = load_tools()
    return [("PreToolUse", tools[t]["hook_matcher"], tools[t]["hook_command"]) for t in ids if tools[t].get("hook_command")]


def apply_tools(ids: list[str], scope: str, base: Path, do_install: bool) -> list[str]:
    """Install prerequisites and enable each tool; returns the ids that are now active."""
    tools, active = load_tools(), []
    for tid in ids:
        tool = tools[tid]
        if problem := ensure_needs(tid, tool, do_install):
            warn(f"{tid}: skipped, {problem}")
            continue
        good, why = apply_tool(tid, tool, scope, base)
        (ok if good else warn)(f"{tid}: {'enabled' if good else 'failed, ' + why}")
        if good:
            active.append(tid)
    return active


def register(root: Path, add: bool) -> None:
    lines = PROJECTS_FILE.read_text(encoding="utf-8").splitlines() if PROJECTS_FILE.exists() else []
    lines = [l for l in lines if l and l != str(root)] + ([str(root)] if add else [])
    PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROJECTS_FILE.write_text("".join(l + "\n" for l in lines), encoding="utf-8")


def confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise Fatal("Not a terminal: rerun with --yes to confirm.")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def edit_settings(path: Path, fn) -> None:
    """Apply fn to a settings.json dict; refuse to touch invalid JSON."""
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError as e:
        raise Fatal(f"{path} is not valid JSON ({e}). Fix it first; nothing was changed.")
    data = fn(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def tool_plan(ids: list[str]) -> str:
    tools = load_tools()
    missing = [n for t in ids for n in tools[t].get("needs", []) if not (shutil.which(n) or (bin_dir() / n).exists())]
    return ", ".join(ids) + (f"  (will install: {', '.join(dict.fromkeys(missing))})" if missing else "")


def cmd_install(a) -> int:
    if a.globally:
        return install_global(a)
    root = Path(a.path).resolve() if a.path else (project_root() or Path.cwd())
    if not root.is_dir():
        raise Fatal(f"{root} is not a directory.")
    if not project_root(root):
        warn(f"{root} is not a git repository. Install works, but `scrooge delegate` needs `git init`.")
    claude_md, skill = root / "CLAUDE.md", root / ".claude" / "skills" / "scrooge" / "SKILL.md"
    settings, gitignore = root / ".claude" / "settings.json", root / ".gitignore"
    edit_settings(settings, lambda d: d) if settings.exists() else None  # validate before changing anything
    ids = [] if a.no_tools else enabled_tools(load_config(root))
    head(f"Install Scrooge McToken in {root.name}/")
    print(f"  CLAUDE.md                     {'add/refresh the scrooge block' if claude_md.exists() else 'create with the scrooge block'}")
    print(f"  .claude/settings.json         merge hooks + {len(PERMS)} allow rules (backup in .scrooge/backup/)")
    print("  .claude/skills/scrooge/       architect delegation skill")
    print("  .gitignore                    ignore .scrooge/ (specs, reports, logs)")
    if ids:
        print(f"  toolkit                       {tool_plan(ids)}")
    if not confirm("Proceed?", a.yes):
        print("Cancelled.")
        return EXIT_FAIL
    manifest_file = root / ".scrooge" / "install.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {}
    manifest.setdefault("claude_md_created", not claude_md.exists())
    manifest.setdefault("settings_created", not settings.exists())
    backup = root / ".scrooge" / "backup" / "settings.json"
    if settings.exists() and not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(settings, backup)
    block = (TEMPLATES / "claude-block.md").read_text(encoding="utf-8")
    claude_md.write_text(claude_md_insert(claude_md.read_text(encoding="utf-8") if claude_md.exists() else "", block),
                         encoding="utf-8")
    skill.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TEMPLATES / "skill.md", skill)
    active = apply_tools(ids, "project", root, do_install=True)  # plugin installs write settings.json themselves
    hooks = GUARD_HOOKS + tool_hooks(active)
    edit_settings(settings, lambda d: settings_merge(d, hooks))
    gi = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if ".scrooge/" not in gi.splitlines():
        gitignore.write_text(gi + ("" if not gi or gi.endswith("\n") else "\n") + ".scrooge/\n", encoding="utf-8")
        manifest.setdefault("gitignore_line_added", True)
    manifest["tools"] = sorted(set(manifest.get("tools", [])) | set(active))
    manifest.update(version=VERSION, installed_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    register(root, True)
    ok("Installed. Open Claude Code here once to trust the folder, then ask for a change: it will plan and delegate.")
    if not shutil.which("scrooge"):
        warn("`scrooge` is not on PATH: the hooks and `scrooge delegate` need it. Run the global installer.")
    return EXIT_OK


GLOBAL_MANIFEST = CONFIG_DIR / "global.json"
USER_SETTINGS = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "settings.json"


def install_global(a) -> int:
    ids = [] if a.no_tools else enabled_tools(load_config())
    if not ids:
        raise Fatal("No tools enabled; nothing to install globally.")
    head("Install the Scrooge toolkit globally (every Claude Code session)")
    print(f"  {USER_SETTINGS}  merge hooks (backup in {CONFIG_DIR / 'backup'})")
    print(f"  toolkit: {tool_plan(ids)}")
    print("  The architect/coder split stays per project (`scrooge install` in a repo).")
    if not confirm("Proceed?", a.yes):
        print("Cancelled.")
        return EXIT_FAIL
    backup = CONFIG_DIR / "backup" / "claude-settings.json"
    if USER_SETTINGS.exists() and not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(USER_SETTINGS, backup)
    old = json.loads(GLOBAL_MANIFEST.read_text(encoding="utf-8")) if GLOBAL_MANIFEST.exists() else {}
    if "markets_before" not in old:  # so uninstall removes only the marketplaces Scrooge declared
        cur = json.loads(USER_SETTINGS.read_text(encoding="utf-8")) if USER_SETTINGS.exists() else {}
        old["markets_before"] = sorted(cur.get("extraKnownMarketplaces", {}))
    active = apply_tools(ids, "user", Path.home(), do_install=True)
    edit_settings(USER_SETTINGS, lambda d: settings_merge(d, tool_hooks(active), perms=[]))
    old["tools"] = sorted(set(old.get("tools", [])) | set(active))
    GLOBAL_MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    GLOBAL_MANIFEST.write_text(json.dumps(old), encoding="utf-8")
    ok("Toolkit installed globally. Restart Claude Code sessions to load it.")
    return EXIT_OK


def uninstall_global(a) -> int:
    manifest = json.loads(GLOBAL_MANIFEST.read_text(encoding="utf-8")) if GLOBAL_MANIFEST.exists() else {}
    ids = manifest.get("tools", [])
    if not confirm(f"Remove the global toolkit ({', '.join(ids) or 'nothing recorded'})?", a.yes):
        return EXIT_FAIL
    tools = load_tools()
    for tid in ids:
        if tid in tools:
            remove_tool(tid, tools[tid], "user", Path.home())
    keep = set(manifest.get("markets_before", []))

    def clean(d: dict) -> dict:
        d = settings_unmerge(d, {c for *_, c in tool_hooks(ids)}, perms=[])
        markets = d.get("extraKnownMarketplaces")
        if isinstance(markets, dict):
            for name in [m for m in markets if m not in keep]:
                del markets[name]
            if not markets:
                del d["extraKnownMarketplaces"]
        return d
    if USER_SETTINGS.exists():
        edit_settings(USER_SETTINGS, clean)
    GLOBAL_MANIFEST.unlink(missing_ok=True)
    ok("Global toolkit removed. Installed binaries (rtk, obscura) were kept.")
    return EXIT_OK


def cmd_uninstall(a) -> int:
    if a.globally:
        return uninstall_global(a)
    root = Path(a.path).resolve() if a.path else (project_root() or Path.cwd())
    manifest_file = root / ".scrooge" / "install.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {}
    head(f"Uninstall Scrooge McToken from {root.name}/")
    if not confirm("Remove the scrooge block, hooks, permissions, skills and project tools?", a.yes):
        print("Cancelled.")
        return EXIT_FAIL
    tools = load_tools()
    for tid in manifest.get("tools", []):
        if tid in tools:
            remove_tool(tid, tools[tid], "project", root)
    claude_md = root / "CLAUDE.md"
    if claude_md.exists():
        text = claude_md_remove(claude_md.read_text(encoding="utf-8"))
        if not text and manifest.get("claude_md_created"):
            claude_md.unlink()
        else:
            claude_md.write_text(text, encoding="utf-8")
    settings = root / ".claude" / "settings.json"
    if settings.exists():
        try:
            s = settings_unmerge(json.loads(settings.read_text(encoding="utf-8")))
        except ValueError:
            warn(f"{settings} is not valid JSON; left untouched.")
        else:
            if not s and manifest.get("settings_created"):
                settings.unlink()
            else:
                settings.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    mcp = root / ".mcp.json"
    if mcp.exists() and json.loads(mcp.read_text(encoding="utf-8") or "{}") in ({}, {"mcpServers": {}}):
        mcp.unlink()
    shutil.rmtree(root / ".claude" / "skills" / "scrooge", ignore_errors=True)
    for d in (root / ".claude" / "skills", root / ".claude"):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    gitignore = root / ".gitignore"
    if manifest.get("gitignore_line_added") and gitignore.exists():
        lines = [l for l in gitignore.read_text(encoding="utf-8").splitlines() if l.strip() != ".scrooge/"]
        if lines:
            gitignore.write_text("\n".join(lines) + "\n", encoding="utf-8")
        else:
            gitignore.unlink()
    if a.purge:
        shutil.rmtree(root / ".scrooge", ignore_errors=True)
    elif manifest_file.exists():
        manifest_file.unlink()
    register(root, False)
    ok("Uninstalled." + ("" if a.purge else " Specs and reports in .scrooge/ were kept (use --purge to delete them)."))
    return EXIT_OK


# ---------------------------------------------------------------- toolkit commands, read guard, usage

def cmd_tools(a) -> int:
    root = project_root()
    tools = load_tools()
    if a.action in ("enable", "disable"):
        if a.id not in tools:
            raise Fatal(f"Unknown tool {a.id!r}. Known: {', '.join(tools)}")
        target = CONFIG_FILE if a.globally or not root else root / ".scrooge.toml"
        cfg = load_config(None if a.globally else root)
        cur = enabled_tools(cfg)
        new = list(dict.fromkeys([*cur, a.id])) if a.action == "enable" else [t for t in cur if t != a.id]
        toml_set(target, "tools", "enabled", new)
        ok(f"{a.id} {a.action}d in {target}")
        # apply now where Scrooge is installed
        if a.globally and GLOBAL_MANIFEST.exists():
            gm = json.loads(GLOBAL_MANIFEST.read_text(encoding="utf-8"))
            ids = set(gm.get("tools", []))
            if a.action == "enable":
                ids |= set(apply_tools([a.id], "user", Path.home(), do_install=True))
                edit_settings(USER_SETTINGS, lambda d: settings_merge(d, tool_hooks(sorted(ids)), perms=[]))
            elif a.id in ids:
                remove_tool(a.id, tools[a.id], "user", Path.home())
                edit_settings(USER_SETTINGS, lambda d: settings_unmerge(d, {c for *_, c in tool_hooks([a.id])}, perms=[]))
                ids.discard(a.id)
            GLOBAL_MANIFEST.write_text(json.dumps({"tools": sorted(ids)}), encoding="utf-8")
        elif root and (mf := root / ".scrooge" / "install.json").exists():
            m = json.loads(mf.read_text(encoding="utf-8"))
            ids = set(m.get("tools", []))
            settings = root / ".claude" / "settings.json"
            if a.action == "enable":
                ids |= set(apply_tools([a.id], "project", root, do_install=True))
                edit_settings(settings, lambda d: settings_merge(d, GUARD_HOOKS + tool_hooks(sorted(ids))))
            elif a.id in ids:
                remove_tool(a.id, tools[a.id], "project", root)
                edit_settings(settings, lambda d: settings_unmerge(d, {c for *_, c in tool_hooks([a.id])}, perms=[]))
                ids.discard(a.id)
            m["tools"] = sorted(ids)
            mf.write_text(json.dumps(m, indent=1), encoding="utf-8")
        print("Restart Claude Code (or /reload-plugins) to pick up the change.")
        return EXIT_OK
    cfg = load_config(root)
    wanted = enabled_tools(cfg)
    here = set(json.loads((root / ".scrooge" / "install.json").read_text())["tools"]) \
        if root and (root / ".scrooge" / "install.json").exists() else set()
    glob = set(json.loads(GLOBAL_MANIFEST.read_text())["tools"]) if GLOBAL_MANIFEST.exists() else set()
    for tid, tool in tools.items():
        missing = [n for n in tool.get("needs", []) if not (shutil.which(n) or (bin_dir() / n).exists())]
        where = ", ".join(w for w, on in (("project", tid in here), ("global", tid in glob)) if on) or "-"
        state = paint("32", f"{'on':<4}") if tid in wanted else paint("2", f"{'off':<4}")
        print(f"{paint('1', f'{tid:<13}')} {state} active: {where:<16} {tool['kind']:<7} {tool['what']}")
        if missing:
            print(f"{'':19}{paint('33', 'missing: ' + ', '.join(missing))}")
    print("\non/off = enabled in config · `scrooge tools enable|disable <id> [--global]`")
    return EXIT_OK


TEXT_SKIP = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".ipynb"}


def readguard_decision(ti: dict, cfg: dict, env: dict) -> tuple[bool, str]:
    if env.get("SCROOGE_ROLE") == "coder" or ti.get("offset") or ti.get("limit"):
        return True, ""
    p = Path(ti.get("file_path") or "")
    limit = cfg.get("read_guard", {}).get("max_lines", 800)
    if p.suffix.lower() in TEXT_SKIP or not p.is_file():
        return True, ""
    try:
        with open(p, "rb") as f:
            lines = sum(chunk.count(b"\n") for chunk in iter(lambda: f.read(1 << 20), b""))
    except OSError:
        return True, ""
    if lines <= limit:
        return True, ""
    return False, (f"Scrooge read guard: {p.name} has {lines} lines (limit {limit}). Grep for what you need, or Read "
                   f"with offset/limit on the relevant range. Raise [read_guard] max_lines in .scrooge.toml if needed.")


def cmd_readguard(a) -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return EXIT_OK
    root = project_root(Path(data.get("cwd") or os.getcwd()))
    allowed, msg = readguard_decision(data.get("tool_input") or {}, load_config(root), dict(os.environ))
    if not allowed:
        print(msg, file=sys.stderr)
        return 2
    return EXIT_OK


def cmd_usage(a) -> int:
    """Claude token use from Claude Code's local logs (ccusage), plus free-coder tokens from Scrooge logs."""
    npx = shutil.which("npx")
    if not npx:
        raise Fatal("ccusage needs Node.js (npx).")
    env = {**os.environ, "DO_NOT_TRACK": "1"}  # ccusage pings usage stats otherwise
    args = [npx, "-y", "ccusage@latest", a.period, "--offline"] + (["--json"] if a.json else [])
    return subprocess.run(args, env=env).returncode


# ---------------------------------------------------------------- global setup, providers, models

def cmd_setup(a) -> int:
    head("Scrooge McToken global setup")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CODER_HOME.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text("# Scrooge McToken user config. Keys here override scrooge/default.toml.\n"
                               "# Example:\n# [coder]\n# model = \"nvidia_nim/<model>\"\n", encoding="utf-8")
        ok(f"created {CONFIG_FILE}")
    else:
        ok(f"kept existing {CONFIG_FILE}")
    env = read_env(FCC_ENV)
    cfg = load_config()
    wanted = {"FCC_OPEN_BROWSER": "false", "MESSAGING_PLATFORM": "none", "MODEL": cfg["coder"]["model"],
              "KILO_API_KEY": "anonymous"}  # Kilo serves free models anonymously; FCC wants some key
    for k, v in wanted.items():
        if k not in env:
            set_env(FCC_ENV, k, v)
            ok(f"{FCC_ENV}: set {k}")
    if not IS_WIN and FCC_ENV.exists():
        FCC_ENV.chmod(0o600)
    return cmd_health(argparse.Namespace(offline=True))


def cmd_health(a) -> int:
    head("Scrooge McToken health")
    failures = 0

    def check(cond: bool, good: str, badmsg: str) -> None:
        nonlocal failures
        if cond:
            ok(good)
        else:
            failures += 1
            bad(badmsg)

    claude = shutil.which("claude")
    ver = subprocess.run([claude, "--version"], capture_output=True, text=True).stdout.strip() if claude else ""
    check(bool(claude), f"Claude Code {ver}", "Claude Code not found (npm install -g @anthropic-ai/claude-code)")
    check(bool(shutil.which("git")), "git", "git not found")
    check(bool(fcc_bin("fcc-claude")), "free-claude-code (fcc-claude)", "free-claude-code missing: uv tool install free-claude-code")
    check(bool(shutil.which("scrooge")), "scrooge on PATH", "scrooge not on PATH (hooks need it): run install.sh / install.ps1")
    root = project_root()
    cfg = load_config(root)
    probs = safety_problems(cfg)
    check(not probs, "safety: coder chain and FCC models are free-only, coder has no Anthropic credentials",
          "safety: " + "; ".join(probs))
    prov, env = provider_table(cfg), read_env(FCC_ENV)
    print(f"  coder chain: {' → '.join(chain(cfg))}")
    for p in dict.fromkeys(r.partition("/")[0] for r in chain(cfg)):
        info = prov.get(p, {})
        key = env.get(info.get("key_env", "")) or os.environ.get(info.get("key_env", ""))
        check(bool(key) or info.get("key_optional", False),
              f"{p}: {'anonymous access' if key in (None, '', 'anonymous') else 'key set'}",
              f"{p}: no key. Run `scrooge key {p}` ({info.get('key_url', '')})")
    if root:
        installed = (root / ".scrooge" / "install.json").exists()
        (ok if installed else warn)(f"project {root.name}: {'installed' if installed else 'not installed (scrooge install)'}")
    if a.offline:
        return EXIT_OK if not failures else EXIT_FAIL
    check(ensure_proxy(), f"FCC proxy up at {FCC_URL}", f"FCC proxy not reachable at {FCC_URL} (try: fcc-server)")
    if proxy_up():
        good, detail = ping(chain(cfg)[0])
        check(good, f"model {chain(cfg)[0]} answered in {detail}", f"model {chain(cfg)[0]} failed: {detail}")
    return EXIT_OK if not failures else EXIT_FAIL


def cmd_providers(a) -> int:
    cfg = load_config()
    prov, env, allowed = provider_table(cfg), read_env(FCC_ENV), cfg["safety"]["free_providers"]
    if a.action in ("allow", "deny"):
        if not a.id:
            raise Fatal("Usage: scrooge providers allow|deny <provider-id>")
        if a.action == "allow" and a.id not in prov:
            if not a.pattern:
                raise Fatal(f"{a.id} is not in providers.toml: pass --pattern REGEX matching its free model ids.")
            toml_set(CONFIG_FILE, f"providers.{a.id}", "free_model_pattern", a.pattern)
        new = list(dict.fromkeys([*allowed, a.id])) if a.action == "allow" else [p for p in allowed if p != a.id]
        toml_set(CONFIG_FILE, "safety", "free_providers", new)
        (warn if a.action == "allow" else ok)(
            f"{a.id} {'allowed: you are asserting its matching models are free' if a.action == 'allow' else 'removed from the allowlist'}")
        return EXIT_OK
    for pid, info in prov.items():
        key = info.get("key_env", "")
        val = env.get(key) or os.environ.get(key)
        state = paint("32", f"{'allowed':<12}") if pid in allowed else paint("2", f"{'not allowed':<12}")
        if val and val != "anonymous":
            keytxt = "key set"
        else:
            keytxt = "anonymous, no key needed" if info.get("key_optional") else f"no key: {info.get('key_url', '')}"
        print(f"{paint('1', f'{pid:<12}')} {info.get('name', ''):<17} {state} {keytxt}")
        print(f"    limits:  {info.get('limits', 'unknown')}")
        print(f"    privacy: {info.get('privacy', 'unknown')}")
    print("\nLimits are documented values checked on 2026-12-09; no free tier is unlimited or permanent.")
    return EXIT_OK


def fetch_models(pid: str, info: dict, env: dict) -> list[tuple[str, int | None]]:
    url = info.get("models_url")
    if not url:
        raise Fatal(f"{pid}: no model listing endpoint known.")
    key = env.get(info.get("key_env", "")) or os.environ.get(info.get("key_env", ""))
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    pattern = info.get("free_model_pattern")
    return [(m["id"], m.get("context_length")) for m in data.get("data", [])
            if pattern and re.search(pattern, m["id"])]


def cmd_models(a) -> int:
    cfg = load_config(project_root())
    prov, env, current = provider_table(cfg), read_env(FCC_ENV), chain(cfg)
    for pid in [a.provider] if a.provider else cfg["safety"]["free_providers"]:
        if pid not in prov:
            bad(f"{pid}: unknown provider")
            continue
        try:
            models = fetch_models(pid, prov[pid], env)
        except Fatal as e:
            warn(str(e))
            continue
        except Exception as e:
            bad(f"{pid}: could not list models ({e})")
            continue
        head(f"{pid} ({len(models)} free models)")
        for mid, ctx in sorted(models):
            ref = f"{pid}/{mid}"
            mark = paint("32", "*") if ref in current else " "
            print(f" {mark} {ref:<64} {f'{ctx // 1000}k ctx' if ctx else ''}")
    print("\n* = in your coder chain. Check a model with `scrooge test <ref>`, then `scrooge switch <ref>`.")
    return EXIT_OK


def run_model_test(model: str, cfg: dict) -> tuple[bool, str]:
    """Real agentic check: the model must edit a file with tools and run a command."""
    with tempfile.TemporaryDirectory(prefix="scrooge-test-") as tmp:
        root = Path(tmp)
        (root / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        g = ["-c", "user.email=scrooge@localhost", "-c", "user.name=scrooge"]
        subprocess.run(["git", "init", "-q"], cwd=root)
        subprocess.run(["git", *g, "add", "-A"], cwd=root)
        subprocess.run(["git", *g, "commit", "-qm", "init"], cwd=root)
        prompt = ("calc.py has a bug: add() must return the sum. Fix it, then run "
                  "`python3 -c \"import calc; assert calc.add(2, 3) == 5; print('ok')\"` and report.")
        res = run_coder(root, prompt, model, cfg, None, root / ".git" / "scrooge-test.jsonl")
        r = subprocess.run([sys.executable, "-c", "import calc; assert calc.add(2, 3) == 5"], cwd=root,
                           capture_output=True)
        ran = len(res["commands"])
        detail = f"{res['seconds']}s, {res.get('turns', 0)} turns, {ran} command(s) run"
        if r.returncode == 0:
            return True, detail
        why = "provider unavailable or rate-limited" if provider_failure(res) else (res.get("result") or "no result")[:200]
        return False, f"{detail}; file not fixed ({why})"


def cmd_test(a) -> int:
    cfg = load_config(project_root())
    model = a.model or chain(cfg)[0]
    if not is_free(model, cfg):
        raise Fatal(f"{model!r} is not a free model on the allowlist.")
    print(f"Testing {model} on a scratch repo (tool calls + file edit + command)...")
    good, detail = run_model_test(model, cfg)
    (ok if good else bad)(f"{model}: {'PASS' if good else 'FAIL'} ({detail})")
    return EXIT_OK if good else EXIT_FAIL


def cmd_switch(a) -> int:
    root = project_root()
    cfg = load_config(root)
    if not is_free(a.model, cfg):
        raise Fatal(f"{a.model!r} is not a free model on the allowlist (see `scrooge providers`).")
    if not a.no_test:
        print(f"Testing {a.model} first (skip with --no-test)...")
        good, detail = run_model_test(a.model, cfg)
        if not good:
            bad(f"{a.model} failed the agentic test: {detail}. Not switched.")
            return EXIT_FAIL
        ok(f"test passed ({detail})")
    target = (root / ".scrooge.toml") if a.project else CONFIG_FILE
    if a.project and not root:
        raise Fatal("--project needs to run inside a git repository.")
    toml_set(target, "coder", "model", a.model)
    ok(f"coder model = {a.model}  ({target})")
    return EXIT_OK


def cmd_key(a) -> int:
    cfg = load_config()
    info = provider_table(cfg).get(a.provider)
    if not info or not info.get("key_env"):
        raise Fatal(f"Unknown provider {a.provider!r}. See `scrooge providers`.")
    print(f"Create a key at {info.get('key_url')}")
    value = sys.stdin.readline().strip() if a.stdin else getpass.getpass(f"{info['key_env']} (input hidden): ").strip()
    if not value:
        raise Fatal("Empty key; nothing changed.")
    set_env(FCC_ENV, info["key_env"], value)
    ok(f"stored {info['key_env']} in {FCC_ENV} (permissions 600)")
    if proxy_up():
        proxy_stop()
        ok("stopped the running FCC proxy so it reloads the key (it restarts on next use)")
    if a.provider not in cfg["safety"]["free_providers"]:
        warn(f"{a.provider} is not on the free allowlist; `scrooge providers allow {a.provider}` to use it.")
    return EXIT_OK


def cmd_proxy(a) -> int:
    if a.action == "stop":
        proxy_stop()
        ok("FCC proxy stopped")
    elif a.action == "start":
        (ok if ensure_proxy() else bad)(f"FCC proxy at {FCC_URL}")
    else:
        (ok if proxy_up() else warn)(f"FCC proxy {'up' if proxy_up() else 'down (starts on demand)'} at {FCC_URL}")
    return EXIT_OK


def coder_periods(hist: list[dict], since: float | None = None, now: float | None = None) -> dict:
    """Free-coder runs and tokens per period. Days are local calendar days, as ccusage counts Claude's.
    Paid runs (Sonnet) are excluded: they count as Claude spend, not free coder tokens."""
    lt = time.localtime(now or time.time())
    starts = {k: time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - back, 0, 0, 0, 0, 0, -1))
              for k, back in (("today", 0), ("7d", 6), ("30d", 29))}
    starts["all"] = 0.0
    if since is not None:
        starts["chat"] = since
    out = {}
    for k, t in starts.items():
        rows = [h for h in hist if h["ts"] >= t and not h.get("paid", False)]
        out[k] = {"runs": len(rows), "ok": sum(h["status"] == "OK" for h in rows),
                  "rate_limited": sum(len(h.get("rate_limited", [])) for h in rows),
                  "coder_tokens_in": sum(h.get("coder_tokens", {}).get("input", 0) for h in rows),
                  "coder_tokens_out": sum(h.get("coder_tokens", {}).get("output", 0) for h in rows)}
    return out


def status_data(root: Path | None, since: float | None = None) -> dict:
    cfg = load_config(root)
    prov, env = provider_table(cfg), read_env(FCC_ENV)
    tools = load_tools()
    here = json.loads((root / ".scrooge" / "install.json").read_text(encoding="utf-8")) \
        if root and (root / ".scrooge" / "install.json").exists() else None
    glob = json.loads(GLOBAL_MANIFEST.read_text(encoding="utf-8")).get("tools", []) if GLOBAL_MANIFEST.exists() else []
    enabled = enabled_tools(cfg)
    hist = []
    if HISTORY.exists():
        hist = [json.loads(l) for l in HISTORY.read_text(encoding="utf-8").splitlines() if l.strip()]
    live = None
    if root and (root / ".scrooge" / "live.json").exists():
        try:
            live = json.loads((root / ".scrooge" / "live.json").read_text(encoding="utf-8"))
        except ValueError:
            live = None
    return {
        "version": VERSION,
        "project": {"root": str(root) if root else None, "installed": here is not None,
                    "guard": bool(cfg["architect"].get("enforce_no_edit", True))},
        "coder": {"chain": chain(cfg), "max_turns": cfg["coder"]["max_turns"],
                  "mode": cfg["coder"].get("mode", "free"), "paid_model": cfg["coder"].get("paid_model", "claude-sonnet-5-5")},
        "proxy": {"url": FCC_URL, "up": proxy_up()},
        "safety": safety_problems(cfg),
        "providers": [{"id": pid, "name": i.get("name"), "allowed": pid in cfg["safety"]["free_providers"],
                       "key": bool(env.get(i.get("key_env", "")) not in (None, "", "anonymous")),
                       "key_optional": bool(i.get("key_optional")), "limits": i.get("limits")}
                      for pid, i in prov.items()],
        "tools": [{"id": tid, "name": tl["name"], "kind": tl["kind"], "enabled": tid in enabled,
                   "project": bool(here and tid in here.get("tools", [])), "global": tid in glob,
                   "missing": [n for n in tl.get("needs", []) if not (shutil.which(n) or (bin_dir() / n).exists())]}
                  for tid, tl in tools.items()],
        "live": live,
        "periods": coder_periods(hist, since),
        "history": hist[-10:],
    }


def cmd_status(a) -> int:
    data = status_data(project_root(), a.since)
    if a.json:
        print(json.dumps(data))
        return EXIT_OK
    head("Scrooge McToken status")
    print(f"  coder: {' → '.join(data['coder']['chain'])}   proxy: {'up' if data['proxy']['up'] else 'down'}")
    t = data["periods"]["today"]
    print(f"  today: {t['runs']} runs, {t['ok']} OK, {t['rate_limited']} rate-limited, "
          f"{t['coder_tokens_in']:,} free input tokens")
    if data["live"]:
        lv = data["live"]
        print(f"  last/current task: {lv.get('task')} {lv.get('state')} {lv.get('status', '')}")
    return EXIT_OK


def cmd_set(a) -> int:
    """Small config switches for the CLI and the Claude Code panel."""
    root = project_root()
    target = CONFIG_FILE if a.globally or not root else root / ".scrooge.toml"
    if a.key == "guard":
        if a.value not in ("on", "off"):
            raise Fatal("Usage: scrooge set guard on|off [--global]")
        toml_set(target, "architect", "enforce_no_edit", a.value == "on")
        ok(f"edit guard {a.value} ({target})")
    elif a.key == "max-lines":
        toml_set(target, "read_guard", "max_lines", int(a.value))
        ok(f"read guard limit = {a.value} lines ({target})")
    elif a.key == "mode":
        if a.value not in ("free", "adaptive"):
            raise Fatal("Usage: scrooge set mode free|adaptive [--global]")
        toml_set(target, "coder", "mode", a.value)
        ok(f"coder mode = {a.value} ({target})")
    else:
        raise Fatal("Known keys: guard, max-lines, mode")
    return EXIT_OK


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scrooge", description="Claude architects, a free cloud model codes, Claude reviews.")
    ap.add_argument("--version", action="version", version=f"scrooge-mctoken {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("delegate", help="run the free coder on a spec (or --fix the last task)")
    p.add_argument("spec", nargs="?", help="spec file, or - for stdin")
    p.add_argument("--fix", help="correction instructions for the last task (continues its session)")
    p.add_argument("--model", help="use this free model for this run only")
    p.add_argument("--tier", choices=["free", "sonnet", "auto"], default="auto",
                   help="model tier: free (free chain only), sonnet (paid Sonnet directly), auto (free chain, then Sonnet on failure in adaptive mode)")
    p.set_defaults(fn=cmd_delegate)
    sub.add_parser("last", help="print the last delegation report").set_defaults(fn=cmd_last)

    p = sub.add_parser("install", help="install Scrooge + toolkit in a project (or the toolkit with --global)")
    p.add_argument("path", nargs="?")
    p.add_argument("-y", "--yes", action="store_true")
    p.add_argument("--global", dest="globally", action="store_true", help="toolkit for every Claude Code session")
    p.add_argument("--no-tools", action="store_true", help="only the architect/coder setup")
    p.set_defaults(fn=cmd_install)
    p = sub.add_parser("uninstall", help="remove Scrooge from a project")
    p.add_argument("path", nargs="?")
    p.add_argument("-y", "--yes", action="store_true")
    p.add_argument("--purge", action="store_true", help="also delete .scrooge/ (specs, reports, logs)")
    p.add_argument("--global", dest="globally", action="store_true", help="remove the global toolkit")
    p.set_defaults(fn=cmd_uninstall)
    p = sub.add_parser("tools", help="list the toolkit; enable/disable a tool")
    p.add_argument("action", nargs="?", choices=["list", "enable", "disable"], default="list")
    p.add_argument("id", nargs="?")
    p.add_argument("--global", dest="globally", action="store_true")
    p.set_defaults(fn=cmd_tools)
    p = sub.add_parser("status", help="state of the coder, proxy, tools and runs")
    p.add_argument("--json", action="store_true")
    p.add_argument("--since", type=float, help="also count free-coder use since this Unix time (the chat's start)")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("usage", help="Claude token usage from local logs (ccusage)")
    p.add_argument("period", nargs="?", choices=["daily", "weekly", "monthly", "session"], default="daily")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_usage)

    sub.add_parser("setup", help="global one-time setup (run by the installer)").set_defaults(fn=cmd_setup)
    p = sub.add_parser("health", help="check tools, safety, keys, proxy and the coder model")
    p.add_argument("--offline", action="store_true", help="skip the proxy and model ping")
    p.set_defaults(fn=cmd_health)
    p = sub.add_parser("providers", help="list free providers, limits and keys; allow/deny one")
    p.add_argument("action", nargs="?", choices=["list", "allow", "deny"], default="list")
    p.add_argument("id", nargs="?")
    p.add_argument("--pattern", help="regex for free model ids (new providers only)")
    p.set_defaults(fn=cmd_providers)
    p = sub.add_parser("models", help="list free models served right now")
    p.add_argument("provider", nargs="?")
    p.set_defaults(fn=cmd_models)
    p = sub.add_parser("test", help="agentic smoke test of a model on a scratch repo")
    p.add_argument("model", nargs="?")
    p.set_defaults(fn=cmd_test)
    p = sub.add_parser("switch", help="set the coder model (tested first)")
    p.add_argument("model")
    p.add_argument("--project", action="store_true", help="write to this repo's .scrooge.toml")
    p.add_argument("--no-test", action="store_true")
    p.set_defaults(fn=cmd_switch)
    p = sub.add_parser("key", help="store a provider API key in FCC's env file")
    p.add_argument("provider")
    p.add_argument("--stdin", action="store_true", help="read the key from stdin")
    p.set_defaults(fn=cmd_key)
    p = sub.add_parser("proxy", help="FCC proxy status/start/stop")
    p.add_argument("action", nargs="?", choices=["status", "start", "stop"], default="status")
    p.set_defaults(fn=cmd_proxy)
    p = sub.add_parser("set", help="config switches: guard on|off, max-lines N, mode free|adaptive")
    p.add_argument("key", choices=["guard", "max-lines", "mode"])
    p.add_argument("value")
    p.add_argument("--global", dest="globally", action="store_true")
    p.set_defaults(fn=cmd_set)
    sub.add_parser("guard", help=argparse.SUPPRESS).set_defaults(fn=cmd_guard)
    p = sub.add_parser("snapguard", help=argparse.SUPPRESS)
    p.add_argument("phase", choices=["pre", "post"])
    p.set_defaults(fn=cmd_snapguard)
    sub.add_parser("readguard", help=argparse.SUPPRESS).set_defaults(fn=cmd_readguard)

    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)  # keep our lines ordered with installer subprocess output
    try:
        return a.fn(a)
    except Fatal as e:
        print(paint("31", "scrooge: ") + str(e), file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
