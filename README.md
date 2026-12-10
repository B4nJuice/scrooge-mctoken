<div align="center">

# 🪙 Scrooge McToken

**Claude thinks. A free cloud model codes. Claude reviews.**

A drop-in toolkit for [Claude Code](https://code.claude.com) that sends the expensive part of development (writing code, running tests, debugging) to free cloud models, and keeps your Claude tokens for planning and review.

![MIT](https://img.shields.io/badge/license-MIT-2e7d32?style=flat-square)
![Platforms](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-555?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11%2B%20stdlib%20only-3776ab?style=flat-square)
![No paid fallback](https://img.shields.io/badge/paid%20fallback-never-c62828?style=flat-square)

<img src="docs/img/delegate.svg" alt="A Scrooge delegation report: the free coder's summary, the commands it really ran, and the diff stat" width="760">

</div>

## How it works

```mermaid
flowchart LR
    U([You]) -->|request| A["Claude Code<br/><b>architect</b><br/>your subscription"]
    A -->|"short spec<br/>scrooge delegate"| S["scrooge<br/>orchestrator"]
    S -->|"claude -p<br/>isolated, no Anthropic credentials"| F["free-claude-code<br/>local proxy"]
    F --> P["Free cloud models<br/>NVIDIA NIM · Kilo · OpenRouter"]
    P -.->|edits files, runs tests| R[(your repo)]
    S -->|"≤ 40-line report<br/>+ git diff --stat"| A
    A -->|"git diff on the files that matter<br/>scrooge delegate --fix"| S
    A -->|result| U
```

1. You ask Claude Code for a change, as usual.
2. Claude (the **architect**) reads only the relevant code, writes a short spec to `.scrooge/tasks/`, and runs `scrooge delegate`.
3. `scrooge` starts a second, headless Claude Code (the **coder**). Through [free-claude-code](https://github.com/alishahryar1/free-claude-code) (FCC), it runs on a free cloud model. It edits your files and runs your tests.
4. The architect gets a compact report: the coder's summary, **every shell command it actually ran with ✓/✗**, and the diff stat. It reviews `git diff` on the files that matter, then asks for corrections with `scrooge delegate --fix "..."` until the work is right.

Project-level hooks stop the architect from changing source files itself, by any route: `Edit`/`Write` are blocked, and any source file a shell or MCP call changes (redirects, `sed -i`, scripts…) is put back from a snapshot taken just before the call. The coding work stays with the free model.

## The toolkit: every token saver, wired in automatically

`scrooge install` also sets up a curated toolkit for the project. Anything missing gets installed (Node-based tools need Node.js already on PATH), and each tool is wired into Claude Code through hooks, MCP servers or plugins, so it works without you invoking it.

<img src="docs/img/tools.svg" alt="scrooge tools: the toolkit, enabled and active in this project" width="900">

| Tool | What it saves or adds | How it runs automatically |
|---|---|---|
| [**Ponytail**](https://github.com/DietrichGebert/ponytail) | Smallest complete change: far less generated code and prose | plugin (session hooks) |
| [**RTK**](https://github.com/rtk-ai/rtk) | Compresses shell output (git, tests, ls, grep…) before Claude reads it | `PreToolUse` hook on Bash: `rtk hook claude` |
| [**context-mode**](https://github.com/mksglu/context-mode) | Keeps data-heavy tool output in a local sandbox; Claude pulls only what it needs | plugin (hooks + MCP) |
| [**Code graph**](https://github.com/DeusData/codebase-memory-mcp) | Tree-sitter knowledge graph: ask for symbols and callers instead of reading files | plugin (MCP) |
| **Big-read guard** (built in) | Blocks whole-file reads above 800 lines; asks for a range or a search | `PreToolUse` hook on Read: `scrooge readguard` |
| [**Sculta**](https://github.com/wrong-nebula/sculta) | 3D modelling for agents: parts, booleans, STL/STEP/GLB export, previews | MCP server + skill |
| [**Obscura**](https://github.com/h4ckf0r0day/obscura) | Lightweight Rust headless browser for agents: fetch, JS rendering, scraping | MCP server + [skill](https://github.com/FelipeOFF/obscura-skill) |
| [**ccusage**](https://github.com/ryoppippi/ccusage) | Measures real Claude token use from local logs (no telemetry: `DO_NOT_TRACK=1`) | `scrooge usage` and the panel |
| **Scrooge panel** (this repo) | Live overlay above the prompt, slash commands, toasts | Claude Code plugin |

- **Per project by default:** plugins and MCP servers are registered with `--scope project`, and hooks go into `.claude/settings.json`. `scrooge uninstall` removes all of it.
- **Global when you want:** `scrooge install --global` puts the toolkit in `~/.claude` for every session (backup kept), and `scrooge uninstall --global` restores your settings exactly.
- **Toggle any tool:** `scrooge tools enable|disable <id> [--global]`, or `/scrooge-tool` in Claude Code. `scrooge install --no-tools` skips the toolkit.
- Upstream skills (Sculta, Obscura) are downloaded at install time rather than copied into this repo, so they stay current and keep their own licenses.

> [!NOTE]
> The savings figures these projects publish are their own. Every plugin also adds a little to each session's context, so disable what you don't use.

## Inside Claude Code: the Scrooge panel

The `panel` tool installs a Claude Code plugin (in [`plugin/`](plugin/)).

- **A live overlay above the prompt**, always on (`/scrooge` hides or shows it):
  - who is working now: Claude (paid) or the free model, with the delegation's elapsed time, steps, last command (✓/✗) and rate-limits;
  - a table for this chat, today, 7 days, 30 days and all time: Claude tokens and cost (ccusage, and this session's own turns), free-coder tokens, and the estimated saving (free tokens at your average Claude rate);
  - the coder model and its fallbacks, edit guard, proxy state;
  - safety warnings, plus refresh, guard and hide buttons.
  Providers and the toolkit: `/scrooge providers`, `/scrooge tools`.
- **Slash commands:**
  - `/scrooge status|tools|providers|models|health|last|usage`
  - `/scrooge-switch <model>`
  - `/scrooge-tool enable|disable <id> [--global]`
  - `/scrooge-guard on|off`
  - `/scrooge-key`, which tells you how to enter a key hidden, never in the chat.
- **Toasts** when a delegation finishes, fails, or hits the free quota.

The overlay reads `scrooge status --json` and polls `.scrooge/live.json` every 2 s. A run's history goes to `~/.config/scrooge-mctoken/history.jsonl`.

## Install

**Requirements:** [Claude Code](https://code.claude.com/docs/en/setup), `git`, [`uv`](https://docs.astral.sh/uv/). The installer gets Python and free-claude-code through uv if needed.

**Linux / macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/B4nJuice/scrooge-mctoken/main/install.sh | sh
```

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/B4nJuice/scrooge-mctoken/main/install.ps1 | iex
```

Or from a clone: `git clone https://github.com/B4nJuice/scrooge-mctoken && cd scrooge-mctoken && ./install.sh` (`.\install.ps1` on Windows).

The global install is done once:

| Installed | Where |
|---|---|
| `scrooge` CLI + panel plugin | `~/.local/share/scrooge-mctoken/` + `~/.local/bin/scrooge` (Windows: `%LOCALAPPDATA%\scrooge-mctoken`, `scrooge.cmd`) |
| free-claude-code proxy | `uv tool install free-claude-code` (skipped if already installed) |
| Your config | `~/.config/scrooge-mctoken/config.toml` (Windows: `%APPDATA%\scrooge-mctoken`) |
| Coder's private Claude config | `~/.config/scrooge-mctoken/coder-home/` (no credentials, ever) |
| Provider keys | `~/.fcc/.env`, FCC's own file, `chmod 600` |

Your `~/.claude` is never modified.

<img src="docs/img/health.svg" alt="scrooge health: all checks green and the free model answering" width="760">

## Quick start

```sh
scrooge health                 # tools, safety checks, proxy, live model ping
cd ~/code/my-project
scrooge install                # shows what it will change, asks first
claude                         # accept the "trust this folder" prompt once
```

Then just ask Claude Code for a feature or a fix. Kilo's free gateway works **without any account**, so this works right after install. For bigger and faster models, add a free NVIDIA key (see [Providers](#providers-and-free-limits)).

`scrooge install` changes only these project files, and `scrooge uninstall` reverses each change:

<img src="docs/img/install.svg" alt="scrooge install output listing the files it touches" width="760">

| File | Change |
|---|---|
| `CLAUDE.md` | Adds a short architect section between `<!-- scrooge:start/end -->` markers. Your content is untouched. |
| `.claude/settings.json` | **Merges** the hooks (edit guard, the snapshot guard around Bash and MCP calls, read guard, RTK) and 3 allow rules. Backup in `.scrooge/backup/`. Invalid JSON aborts the install with nothing changed. |
| `.claude/skills/scrooge/SKILL.md` | Delegation procedure, loaded only when Claude needs it (cheaper than putting it in CLAUDE.md). |
| `.gitignore` | Adds `.scrooge/` (specs, reports, logs). |
| `.mcp.json`, `.claude/skills/<tool>/`, `enabledPlugins` | The toolkit's MCP servers, skills and plugins (project scope). |

> [!IMPORTANT]
> Claude Code ignores a project's `permissions.allow` rules until you have **trusted the folder in an interactive session**. Run `claude` in the project once and accept the prompt, otherwise `scrooge delegate` asks for approval every time.

## Commands

| Command | What it does |
|---|---|
| `scrooge install [path]` / `uninstall [path] [--purge]` | Add or remove Scrooge and its toolkit in a project (`-y` skips the prompt, `--no-tools` skips the toolkit) |
| `scrooge install --global` / `uninstall --global` | Toolkit for every Claude Code session |
| `scrooge tools [enable\|disable <id>] [--global]` | List the toolkit or toggle a tool (applied immediately) |
| `scrooge status [--json]` | Coder, proxy, live run, last 24 h (feeds the panel) |
| `scrooge usage [daily\|weekly\|monthly\|session]` | Claude token use from local logs (ccusage) |
| `scrooge set guard on\|off` / `set max-lines N` | Edit guard and read-guard limit |
| `scrooge delegate <spec.md \| ->` | Run the free coder on a spec; prints the report |
| `scrooge delegate --fix "..."` | Send corrections to the same coder session |
| `scrooge delegate --model <ref> <spec>` | One-off run with another free model |
| `scrooge last` | Print the last report again |
| `scrooge health [--offline]` | Check tools, safety, keys, proxy, and ping the model |
| `scrooge providers` | Free providers, documented limits, privacy notes, key status |
| `scrooge providers allow\|deny <id> [--pattern RE]` | Edit the free-provider allowlist |
| `scrooge models [provider]` | Free models served **right now** (live listing) |
| `scrooge test [model]` | Agentic smoke test: the model must fix a bug with tools and run a check |
| `scrooge switch <model> [--project] [--no-test]` | Change the coder model (runs the test first) |
| `scrooge key <provider>` | Store an API key (hidden input) and reload the proxy |
| `scrooge proxy [status\|start\|stop]` | Manage the local FCC proxy |

`scrooge delegate` exit codes: `0` done · `1` coder failed or ran out of turns · `2` config or safety refusal · `3` **every free model is rate-limited or out of quota: stopped, nothing paid was tried**.

<img src="docs/img/models.svg" alt="scrooge models kilo: live list of free models with context sizes" width="760">

## Configuration

Three layers, merged in order: `scrooge/default.toml` (shipped) → `~/.config/scrooge-mctoken/config.toml` (yours) → `<repo>/.scrooge.toml` (per project). TOML, because Python reads it with no dependency.

```toml
[architect]
enforce_no_edit = true                  # block Claude's own source edits (hook)
editable_globs = [".scrooge/*", "*.md"] # what the architect may still edit

[coder]
model = "kilo/nvidia/nemotron-3-ultra-550b-a55b:free"
fallbacks = ["kilo/kilo-auto/free"]     # tried on rate limit / outage, free only
max_turns = 60
timeout_minutes = 30
allowed_tools = ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "TodoWrite"]
disallowed_tools = ["Bash(git push:*)", "Bash(git reset --hard:*)", "Bash(git clean:*)",
                    "Bash(rm -rf:*)", "Bash(sudo:*)", "WebFetch", "WebSearch"]

[safety]
free_providers = ["nvidia_nim", "kilo", "open_router"]
allow_paid_fallback = false             # the only accepted value

[report]
max_summary_lines = 25
max_commands = 15
```

Model references use FCC's `provider/model` format. Change the model with `scrooge switch` or by editing the file; nothing needs reinstalling.

## Providers and free limits

<img src="docs/img/providers.svg" alt="scrooge providers: allowlist, key status, limits and privacy notes" width="760">

| Provider | Account | Documented free limits (checked 2026-12-09) | Default role |
|---|---|---|---|
| **Kilo Gateway** | none needed | ~200 requests/hour per IP; the free model list rotates | ✅ default, works out of the box |
| **NVIDIA NIM** | free key + phone verification ([get one](https://build.nvidia.com/settings/api-keys)) | ~40 requests/min, varies by model | ✅ recommended once you have a key |
| **OpenRouter** `:free` | free key | 20 req/min, **50 req/day** across all free models (1,000/day after a one-time $10 purchase) | ✅ allowed, good last resort |
| Groq, Gemini API | free key | too few tokens or requests for an agent | ❌ listed, not allowed |

Not free anymore in 2026, and excluded: Gemini CLI login, Qwen Code OAuth, Cerebras, Mistral API, Chutes, ZenMux API, DeepSeek API. The full research is in [`docs/AUDIT-DESIGN.md`](docs/AUDIT-DESIGN.md).

Only models matching each provider's `free_model_pattern` count as free (for example `:free` on Kilo and OpenRouter). **No free tier is unlimited or permanent**, so check `scrooge models` from time to time.

To use NVIDIA NIM:

```sh
scrooge key nvidia_nim
scrooge models nvidia_nim
scrooge switch nvidia_nim/<model-id>    # runs the agentic test before switching
```

> [!WARNING]
> **Privacy:** delegated code is sent to a third-party provider, and most free tiers may log prompts or train on them. Do not use Scrooge on confidential code.

## Safety: how paid calls are prevented

- **The coder has no credentials.** It runs with its own empty `CLAUDE_CONFIG_DIR` and every `ANTHROPIC_*` variable removed. Even a misconfigured route cannot bill your Claude account.
- **A free allowlist is checked before every run.** The coder chain *and* FCC's own `MODEL*` and `MODEL_FALLBACKS` settings must point at free models. If not, `delegate` refuses to start (exit 2).
- **No paid fallback exists.** `allow_paid_fallback = false` is the only accepted value. When the free chain is exhausted, Scrooge stops with exit 3, and the architect is told to report to you, not to code the task itself.
- **The coder is fenced in.** It only works inside the repo (Claude Code's own sandboxing of the working directory), with `acceptEdits` and an explicit tool allowlist. `git push`, `reset --hard`, `clean`, `rm -rf`, `sudo` and web access are denied.
- **Verification is real.** The report lists the shell commands the coder actually executed and their exit status, parsed from Claude Code's event stream. If no test ran, the report says so.
- **Your files are preserved.** Settings are merged, never overwritten. The CLAUDE.md block sits between markers. Everything is reversible with `scrooge uninstall`.

## Does it really save tokens?

Measured on this machine (Claude Code 2.1.341, December 2026):

| Run | Claude tokens (architect) | Free-model tokens (coder) |
|---|---|---|
| Fix `total()` + write 3 tests, then 1 `--fix` round | 0 (driven by `scrooge` directly) | ~29k input + ~105k cached, 1.3k output, 9 turns, $0 |
| "Add `slugify` with tests" through the architect (Sonnet): spec, delegate, review, 1 fix round | 3.2k output, 23k cache writes, 311k cache reads | ~34k input + ~105k cached, 2k output, 10 turns, $0 |

Most of the coder's input is Claude Code's own system prompt and tool schemas, sent with every request. That costs nothing on a free model, but it eats into per-day quotas. Scrooge pays off on real implementation work (features, refactors, test suites, debugging loops). For a one-line edit, delegating costs about as much as doing it directly.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `scrooge delegate` asks for approval every time | Trust the folder once in interactive `claude` (see above). |
| Exit code 3 / `QUOTA` | Free limits reached. Wait, add a key (`scrooge key nvidia_nim`), or `scrooge switch` to another free model. |
| `safety check failed` | Read the listed reason: usually a paid model in `~/.fcc/.env` (`MODEL_FALLBACKS`) or in your config. |
| Coder says it fixed something but tests are ✗ | Tests did not pass. Send `scrooge delegate --fix "..."` with the failing output, or try a stronger model. |
| `fcc-claude not found` | `uv tool install free-claude-code`, then `uv tool update-shell` and open a new terminal. |
| A model fails `scrooge test` | Not all free models handle tool calls well. Pick another from `scrooge models`. |
| Delegation is slow | Free endpoints are shared. Expect 1–3 minutes for a small task. |
| A toolkit tool shows `missing` | `scrooge install` installs it; Node-based tools need Node.js on PATH first. |
| Panel not visible | `/scrooge` opens it; the plugin needs `scrooge` on PATH and a restart after install. |
| Inspect a run in detail | Full event log: `.scrooge/logs/<task>.jsonl`. Proxy log: `~/.fcc/logs/server.log`. |

## Limitations

- **Two processes, by design.** FCC replaces the whole backend of a Claude Code process, and your subscription cannot be routed through it. So the architect and the coder are separate sessions linked by `scrooge`, not a model-tier split inside one session.
- **Free models are weaker than Opus.** Expect correction rounds on harder tasks. The architect's review is what keeps quality up.
- **Free tiers change without notice.** Several disappeared in 2026. Limits in this README are documented values, not guarantees.
- **The edit guard is a guardrail, not a sandbox.** It blocks `Edit`/`Write` and restores source files changed by Bash or MCP calls inside the git project, but it cannot see files outside the repository, gitignored files, or a background process that writes after the call returned. While a delegation runs, all changes are taken as the coder's.
- **Tested on Linux (aarch64).** The Windows and macOS installers are written for those platforms but have not been run on them yet. Reports are welcome.

## Uninstall

```sh
scrooge uninstall              # in each project (the global uninstaller lists them)
./uninstall.sh                 # remove the CLI, keep config and FCC
./uninstall.sh --all           # also remove the config and the free-claude-code tool
```

On Windows: `.\uninstall.ps1 [-All]`. Your FCC keys in `~/.fcc` are never deleted automatically.

## Repository layout

```
install.sh / install.ps1         global installers (one-liner friendly)
uninstall.sh / uninstall.ps1
scrooge/scrooge.py               the CLI: orchestration, install, providers, guard hook (stdlib only)
scrooge/default.toml             default configuration
scrooge/providers.toml           free providers, model patterns, documented limits
scrooge/tools.toml               the toolkit: what to install and how to wire each tool
scrooge/templates/               CLAUDE.md block, architect skill, coder system prompt
plugin/                          the Claude Code plugin: live panel, slash commands, toasts
.claude-plugin/marketplace.json  makes this repo a plugin marketplace
tests/test_scrooge.py            unit tests: python3 -m unittest discover tests
plugin/tests/                    panel tests: claude plugin test plugin
docs/AUDIT-DESIGN.md             provider research and design decisions
```

## Credits

The toolkit installs third-party projects under their own licenses (Ponytail MIT, RTK Apache-2.0/BUSL-1.1, context-mode Elastic-2.0, codebase-memory-mcp, Sculta GPL-3.0, Obscura Apache-2.0, ccusage MIT). None of their code is vendored here.

Scrooge McToken builds on [free-claude-code](https://github.com/alishahryar1/free-claude-code) by Ali Shahryar (AGPL-3.0). It is installed as a separate tool and is not bundled here. Scrooge McToken itself is MIT-licensed. It is not affiliated with Anthropic or any model provider.
