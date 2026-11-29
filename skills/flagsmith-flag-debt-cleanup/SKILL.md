---
name: flagsmith-flag-debt-cleanup
description: Find stale Flagsmith feature flags (unchanged for N days, no overrides, same state in every environment) and archive them with the Flagsmith CLI after a human approves, then verify and offer undo. Use for "clean up old flags", "flag debt", "which flags are stale", "archive unused flags".
license: BSD-3-Clause
compatibility: Needs the Flagsmith CLI v2 (`flagsmith`), already authenticated (`flagsmith init` / `flagsmith login`, or FLAGSMITH_API_KEY), and Python 3.11+. Archiving needs Flagsmith 2.263+.
metadata:
  author: guildgate
  version: "1.0"
---

# Flagsmith flag-debt cleanup

Archive flags nobody needs any more, safely. All Flagsmith work goes through
`scripts/flag_debt.py`, which drives the Flagsmith CLI and prints a few compact lines.
Don't call the CLI yourself for the scan; the script already does it with less output.

## Steps

1. **Check the CLI is ready**: `flagsmith auth status`. If it fails, ask the user to run
   `flagsmith init`. Don't create credentials yourself.
2. **Scan** (read-only):
   `python scripts/flag_debt.py scan --days 30 --envs <comma-separated envs>`
   Use the user's window and environments if they gave them; otherwise use 30 days and
   every environment. Add `--protect <prefix>` for permanent flags the user names (kill
   switches, ops toggles), and ask the user about any flag whose name suggests one.
3. **Show the user the result and stop.** Quote the `ARCHIVE` lines and the confirm
   code, and say that archiving hides flags in the dashboard but SDKs keep receiving
   them, so users see no change. Ask for an explicit yes. A flag that is ON everywhere
   also needs its old code path removed; a flag OFF everywhere is dead code.
4. **Only after the user says yes** to this exact list:
   `python scripts/flag_debt.py apply --code <confirm code>`
   Never guess or reuse a code. If the code is rejected, scan again and ask again.
5. **Report** the apply output: what was archived, that it was verified, and the undo
   command. If the user wants it back: `python scripts/flag_debt.py undo`.

## Safety rules

- Never archive without the user's explicit approval of the list from the latest scan.
- Never pass `--yes` to the CLI yourself, and never delete features; archive only.
- If the user asks to include a flag the scan kept, explain why it was kept (overrides,
  recent change, differs between environments, experiment) and don't archive it.
- Archiving is project-wide. Say so before asking for approval.

## Output to expect

```
checked 11 flags in staging, production; idle >= 30d
  ARCHIVE dark_mode: idle 41d, ON everywhere: remove old code path
  kept: checkout_v2 (differs between environments); new_onboarding (1 override(s))
confirm code: 3fa9c1  (a human must approve before: flag_debt.py apply --code 3fa9c1)
```

The plan is saved in `~/.flagsmith-flag-debt-plan.json` (override with `FLAG_DEBT_PLAN`), so
`undo` works from any directory. If `flagsmith` isn't on PATH (or runs via npx or Docker),
set `FLAGSMITH_CLI` to the command, e.g. `FLAGSMITH_CLI="npx @flagsmith/cli"`.
