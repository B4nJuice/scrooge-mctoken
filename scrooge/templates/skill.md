---
name: scrooge
description: Delegate implementation work to the free cloud coder with `scrooge delegate`, then review its git diff. Use for any feature, bug fix, refactor or test-writing task in a Scrooge McToken project.
---

# Delegating to the free coder

## 1. Plan (cheap)
- Locate the relevant code with Grep/Glob and read only the parts you need.
- Decide the approach. Split big work into tasks the coder can finish in one run (one feature, one bug, one module).

## 2. Spec: `.scrooge/tasks/<short-name>.md`
Keep it under ~40 lines. The coder sees the repository, so point at files instead of pasting them.

```markdown
# Goal
One or two sentences.

# Files
- path/to/file.ext: what changes there
- path/to/new_file.ext: new, purpose

# Requirements
- Behaviour, edge cases, error handling, naming and style constraints.

# Do not
- Things to leave alone (public APIs, unrelated files, dependencies).

# Acceptance
- Exact commands the coder must run and pass, e.g. `pytest tests/test_x.py -q`.
```

Only include code for an exact signature or format the coder must match.

## 3. Run
`scrooge delegate .scrooge/tasks/<short-name>.md` through Bash with `run_in_background: true`. When it finishes, read the output, or run `scrooge last` to print the report again.

Exit codes: 0 done, 1 coder failed or ran out of turns, 2 configuration/safety refusal, 3 free quota exhausted (stop and tell the user).

## 4. Review (targeted)
- The report lists changed files, new files, and every shell command the coder ran with ✓/✗.
- Run `git diff <base> -- <file>` for the files that matter. `<base>` is printed in the report.
- Check the spec's requirements, edge cases, security and unrelated changes.
- No acceptance command in the report, or a ✗ on one: tests did not pass. Say so.

## 5. Correct
`scrooge delegate --fix "<numbered, precise corrections>"` continues the same coder session. Two or three rounds is normal. If the coder keeps failing on the same point, tell the user and suggest a narrower spec or another model (`scrooge models`, `scrooge switch`).

## 6. Report to the user
Changes (files), verification actually run, known gaps. Keep it short.

## Tier (adaptive mode only)
When `scrooge set mode adaptive` is set, the `--tier` flag controls which model runs:
- `--tier free` — free chain only (default when mode is `free`)
- `--tier sonnet` — paid Sonnet directly (via your Claude Code login)
- `--tier auto` (default) — free chain first; if the final status is QUOTA, ERROR or INCOMPLETE, one more attempt on Sonnet

Use `--tier sonnet` when the task is small and you are waiting, or subtle (security, concurrency, tricky logic), or a free run failed twice on it. Otherwise `--tier auto`. Never `sonnet` for bulk or mechanical work.
