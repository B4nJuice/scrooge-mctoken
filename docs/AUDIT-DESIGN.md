# Scrooge McToken: Audit (Phase 1) and Architecture (Phase 2)

> Status: **implemented** (see the [README](../README.md)). Audit date: 2026-12-09.
>
> Changes made during the build:
> - **Kilo is the default provider**: its free gateway answers anonymously, so Scrooge works with no account. NVIDIA NIM is the recommended upgrade once you have a key.
> - The coder uses FCC's `fcc-claude` launcher, which starts the proxy on demand. Models are chosen per call with `--model`, so FCC's `.env` only holds keys.
> - The test project folder must be trusted once in interactive Claude Code for its `permissions.allow` rules to apply.

## 1. Reference test machine

| Item | Value |
|---|---|
| OS | Linux, aarch64 |
| Claude Code | 2.1.341, subscription login |
| Tooling | node 26, Python 3.14.10, uv, git |
| Global Claude config | Left untouched by the toolkit |

## 2. free-claude-code (FCC): what the code actually does

I read the source and the README at commit `c75de5a` (2026-12-07).

- **Architecture.** `fcc-server` is a local FastAPI proxy on port 8082. It accepts Anthropic Messages, OpenAI Chat/Responses and Gemini API calls, and translates them for about 61 providers.
- **How it hooks into Claude Code.** `fcc-claude` starts `claude` with `ANTHROPIC_BASE_URL=http://127.0.0.1:8082` and `ANTHROPIC_AUTH_TOKEN` (see `harnesses/claude.py`). It strips every inherited `ANTHROPIC_*` variable. It also **refuses to start** if a `settings.json` holds env vars that would route around the proxy.
- **Tier routing.** `MODEL` is the default. `MODEL_FABLE`, `MODEL_OPUS`, `MODEL_SONNET` and `MODEL_HAIKU` override it per tier. Values use the `provider/model` format.
- **Config.** Everything lives in `~/.fcc/.env`: keys, models, fallbacks and rate limits. It can run headless with `FCC_OPEN_BROWSER=false`.
- **Reliability.** It has retries, `PROVIDER_RATE_LIMIT`, a concurrency cap, `MODEL_FALLBACKS` and multiple API keys per provider.
- **Install.** `uv tool install free-claude-code`. It requires Python `==3.14.10` exactly (uv can download it). It is licensed AGPL-3.0, so we depend on it rather than vendor it.

### Limits that shape the design

1. **FCC replaces the whole backend of a Claude Code process.** One session cannot send Opus to your Claude subscription and Sonnet to a free model. FCC's `anthropic` provider needs a separately **billed** API key, and subscription OAuth cannot go through the proxy.
   → **Tier routing cannot deliver the requested architecture.** It takes **two processes**: normal `claude` as the architect (subscription), and headless `claude -p` through FCC as the coder (free).
2. **`MODEL_FALLBACKS` will happily call a paid provider** if one is listed there. The toolkit must check the fallbacks against a free-provider allowlist.
3. **Claude Code's system prompt and tool schemas are large,** often tens of thousands of tokens per request. Free tiers that cap tokens per request or per day are unusable even when their request counts look generous (see Groq and GitHub Models below).
4. **Reasoning models with tool calls sometimes break protocol translation.** Each model must pass a tool-call smoke test before it is adopted.

## 3. Free cloud providers (December 2026)

Most figures come from third-party trackers that disagree with each other. Only official docs are marked "(official)". **No provider is unlimited, and several free tiers vanished this year.**

### Viable for an agentic coder

| Provider | FCC id | Free access | Documented limits | Training on prompts | Role |
|---|---|---|---|---|---|
| **NVIDIA NIM** (build.nvidia.com) | `nvidia_nim` | API key, phone verification. Credits ended Sept 2025; replaced by rate limits. | ~40 req/min, varies by model. ~10k req/day cited unofficially. | Free endpoints may train (per an OpenRouter tracker) | **Primary.** Large coding models (GLM-5.x, Kimi K3.x, DeepSeek V4, Nemotron 3 Ultra) with 262k–1M context |
| **Kilo Gateway** | `kilo` | `kilo-auto/free` router plus `(free)` models. No signup required. | ~200 req/hour per IP. HTTP 429 beyond that. | Free models may log and train | **Fallback 1.** Model rotation means behaviour can change underneath you |
| **OpenRouter `:free`** | `open_router` | API key | 20 req/min. **50 req/day** shared across all `:free` models; failed calls count too. 1,000/day only after a one-time **$10 purchase**. | Per model; ~10 of 16 free endpoints may train | **Fallback 2.** 50/day covers about 1–2 agentic tasks. Coding picks: Cohere North Mini Code, Recursive Flint, Poolside Laguna, Nemotron 3.5 Lightning (1M) |

### Free but unusable for Claude Code as the coder

| Provider | Why not |
|---|---|
| Groq | ~1K req/day, but **8K tokens/min and ~200K tokens/day** on gpt-oss-120b. A single Claude Code request can exceed 8K tokens. |
| GitHub Models (official) | **8,000 input tokens per request**, 50–150 req/day. Too small for Claude Code's prompt. |
| Google Gemini API key | ~20 req/day on Flash, ~500 on Flash-Lite. Free prompts may be used for training. |
| Cloudflare Workers AI (official) | 10,000 neurons/day. Kimi K2.6 and K2.7-code require paid billing. |
| OpenCode Zen free models | Free models work **only inside the OpenCode client**, with an unpublished cap and rotating models. They cannot go through FCC/Claude Code. This would only be an option if OpenCode were the coder harness. |

### No longer free (excluded)

| Provider | Status |
|---|---|
| Gemini CLI (Google login) | Free tier ended 2026-06-18 (moved to Antigravity CLI with a weekly quota) |
| Qwen Code OAuth | Ended 2026-04-15 |
| Cerebras | Now $5 credits that need a card on file and expire after 30 days |
| Mistral API | Billing activation required |
| Chutes | Official pricing page: "We do not offer a free tier at this time" |
| ZenMux | Official docs say the free plan is Studio Chat only, with no API access |
| Ollama Cloud | Conflicting reports; its pricing page reportedly bills per token |
| DeepSeek API | Paid (cheap, but not free) |

### Unverified small routers

LLM7.io, TokenRouter, NaraRoute, xKiro and OrcaRouter appear in FCC's catalog with `-free` model ids. I found no reliable source for their limits or terms. They stay **off the default allowlist**; you can opt in per provider.

### Consequences for the toolkit

- **Default chain: Kilo free (`nemotron-3-ultra:free` → `kilo-auto/free`).** NVIDIA NIM and OpenRouter `:free` are on the allowlist for when you add keys. Nothing else is added automatically.
- **No model is hard-coded.** `scrooge models` lists what each provider serves today. `scrooge test <m>` runs a real tool-call edit on a scratch repo before `scrooge switch <m>` accepts the model.
- **Privacy:** the code you delegate goes to a third party, and most free tiers may log it or train on it. **Do not use this on confidential code.**

## 4. Proposed architecture

```
 You ──► claude (subscription)  ARCHITECT
           │  reads only relevant files, writes a short spec
           │  Bash: scrooge delegate .scrooge/tasks/<id>.md
           ▼
        scrooge (Python CLI, stdlib only)  ORCHESTRATOR
           │  1. preflight: proxy up, model and every fallback on the free allowlist
           │  2. record git base (HEAD + working-tree snapshot) for a clean diff
           │  3. run: claude -p "<spec>" with
           │       ANTHROPIC_BASE_URL=<FCC>, CLAUDE_CONFIG_DIR=~/.config/scrooge-mctoken/coder-home
           │       (this dir holds NO Anthropic credentials, so billing is impossible)
           │       --permission-mode acceptEdits, restricted --allowedTools, cwd = project
           │       SCROOGE_ROLE=coder
           │  4. quota exhausted / 429 on the whole chain → STOP, dedicated exit code, no paid retry
           │  5. print a report of at most ~40 lines: coder summary + tests run + git diff --stat
           ▼
        claude -p via FCC ──► NVIDIA NIM / Kilo / OpenRouter (free)  CODER
           edits files, runs tests, debugs
           ▲
 ARCHITECT: targeted git diff → accept, or `scrooge delegate --fix "<what to change>"` (resumes the coder session)
```

### Why these choices

- **Coder = headless Claude Code through FCC**, not OpenCode or Aider. It is already installed, its edit tools are reliable, and it supports `--allowedTools`, `--output-format json` and `--resume`. `--resume` lets a correction continue the coder's session without resending context. It also reads the project's `CLAUDE.md`, so both agents follow the same conventions.
- **Delegation through Bash, not a Claude subagent.** A subagent runs on Claude and spends the tokens we are trying to save. A single Bash call returns a compact report.
- **No MCP server.** It would add nothing over one CLI call and would be one more moving part.
- **Architect edit guard (optional, on by default).** A project-level `PreToolUse` hook denies `Edit`/`Write` on source files when `SCROOGE_ROLE` is unset. Specs (`.scrooge/`) and docs remain editable. The coder runs with `SCROOGE_ROLE=coder` and passes. It can be disabled per project.
- **Cost safety in three layers:**
  - The coder runs with an empty `CLAUDE_CONFIG_DIR` that holds no subscription credentials.
  - Every delegation checks the configured model and fallbacks against the free allowlist.
  - `allow_paid_fallback = false` is the only accepted value.

### Global vs project

| Global (installed once) | Per project (`scrooge install` in the project folder) |
|---|---|
| `~/.local/share/scrooge-mctoken/` (the toolkit) | A managed block in `CLAUDE.md`, between markers, removable |
| `~/.local/bin/scrooge` (+ `scrooge-mctoken` alias) | Hook merged into `.claude/settings.json`, with a `.bak` backup |
| `~/.config/scrooge-mctoken/config.toml` | `.claude/skills/delegate/SKILL.md` (the architect's procedure) |
| `~/.config/scrooge-mctoken/coder-home/` (the coder's isolated config) | Optional `.scrooge.toml` overrides, plus `.scrooge/` for specs and reports (gitignored) |
| FCC via `uv tool`, keys in `~/.fcc/.env` (chmod 600) | |

The config uses **TOML instead of YAML** because Python reads it without any dependency (`tomllib`). One less dependency matters for a cross-OS tool. Example:

```toml
[architect]
enforce_no_edit = true

[coder]
model = "nvidia_nim/<picked with scrooge test>"
fallbacks = ["kilo/kilo-auto/free", "open_router/<picked>:free"]
max_turns = 40
allowed_tools = ["Read", "Edit", "Write", "Glob", "Grep", "Bash"]

[safety]
free_providers = ["nvidia_nim", "kilo", "open_router"]   # opt-in to add more
allow_paid_fallback = false                              # the only accepted value

[report]
max_lines = 40
```

CLI: `scrooge install | uninstall | providers | models [provider] | test-model <m> | switch <m> | health | delegate | quota`.

## 5. Unavoidable costs and limits

- **The architect still spends Claude tokens** on planning and diff review. The saving comes from moving writing, testing and debugging out of your context. Expect a large gain on real implementation work and little or none on small edits. For a one-line change, delegating can cost more, and the skill says so.
- **Quality:** a free model is weaker than Opus. The review loop compensates, but some tasks will need several correction rounds.
- **Quotas:** an agentic task makes roughly 10–60 requests. NIM (~40/min) handles that. OpenRouter's 50/day covers 1–2 tasks. When the whole free chain is exhausted, `scrooge` stops and tells you.
- **Accounts you need to create:** NVIDIA (`nvapi-…` key at build.nvidia.com/settings/api-keys, with phone verification). Optional: OpenRouter. Kilo free needs no key.
- **Windows and macOS:** `install.ps1` and a cross-OS Python CLI will be written, but they can only be **tested here on Linux aarch64**.
- **FCC on aarch64:** wheel availability for its dependencies (grpcio etc.) is not yet verified. That is the first step of Phase 3.
- Free tiers can change or disappear without notice (Gemini CLI, Qwen OAuth, Chutes and Cerebras all did in 2026).
