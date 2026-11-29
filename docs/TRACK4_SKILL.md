# Track 04: the `flagsmith-flag-debt-cleanup` Agent Skill

[`skills/flagsmith-flag-debt-cleanup/`](../skills/flagsmith-flag-debt-cleanup/) takes an
agent through a whole flag-debt cleanup with the Flagsmith CLI (v2):

**scan → explain → human approval → archive → verify → undo**

| Judges look for | How the skill does it |
|---|---|
| Completes the whole job | It finds candidates across environments, explains each one (dead code or fully shipped), archives after approval, verifies that each flag is archived *and* still served to SDKs, and keeps an exact undo. |
| Token efficiency | One script does the CLI calls and prints a small summary, about 6 lines whatever the project size. `SKILL.md` is ~780 tokens. Measured below. |
| Creative use of the CLI | `flag list` for override counts, code references and lifecycle stage. `flagsmith api` reads per-state `updated_at`, which no CLI command shows. `feature list --include-archived` minus `feature list` verifies the archive. `evaluate` proves SDKs still get the flag. |
| Safety around production | A flag is a candidate only if it is unchanged, has no overrides, and is in the same state in every environment. Multivariate flags and `--protect` prefixes are kept. Applying needs the confirm code from the latest scan, so the user must approve the exact list. It archives, never deletes, and `undo` restores. |

## Demo run (27 November 2026)

Setup:

- local self-hosted Flagsmith 2.294.0, Flagsmith CLI v2.0.0;
- Claude Code headless (`claude -p`) with `claude-sonnet-5-5`, the skill in `.claude/skills/`;
- two demo flags, created with the CLI for the run: `legacy_banner` (OFF everywhere) and
  `old_checkout_flow` (ON everywhere).

| Run | Turns | Input tokens (of which cached) | Output tokens | Cost | Outcome |
|---|---:|---:|---:|---:|---|
| **With the skill**, turn 1: "clean up flag debt…" | 4 | 73,671 (65,319) | 585 | $0.033 | Scanned, proposed the 2 right flags, gave its reasons, **stopped and asked** |
| **With the skill**, turn 2: "Yes, archive those two." | 2 | 51,676 (51,006) | 309 | $0.043 | Archived both, verified archived and still served (4/4), gave the undo command |
| Without the skill, turn 1 only (same request, CLI allowed) | 11 | 230,673 (212,284) | 2,490 | $0.092 | **Proposed archiving `checkout_v2` and `new_onboarding`, which have segment overrides**, contradicting its own rule |

With the skill, the scan used **about 3× fewer input tokens and about 4× fewer output
tokens**, in a third of the turns. More importantly, it proposed the right flags. Most of
the input tokens in every run are Claude Code's own system prompt, which is cached.

The scan's raw output for this project:

```
checked 13 flags in staging, production; idle >= 0d
  ARCHIVE legacy_banner: idle 0d, OFF everywhere: dead code
  ARCHIVE old_checkout_flow: idle 0d, ON everywhere: remove old code path
  kept: ai_search (2 override(s)); checkout_v2 (1 override(s)); dark_mode (3 override(s)); guildgate_* (protected); new_onboarding (1 override(s)); pricing_banner (differs between environments); quest_onboarding (multivariate (experiment?))
confirm code: 9b5749  (a human must approve before: flag_debt.py apply --code 9b5749)
```

## A bug this found in Guildgate

Building the skill showed that Flagsmith's `/environments/<key>/featurestates/` returns only
environment defaults, not segment overrides. Guildgate's own stale-flag finder used it, so
it could miss overrides. Both now use `/features/featurestates/?environment=<id>`. A live
test asserts that no flag with segment overrides is ever called stale.

## Run it

```bash
flagsmith init                      # or FLAGSMITH_API_KEY / FLAGSMITH_API_URL
python skills/flagsmith-flag-debt-cleanup/scripts/flag_debt.py scan --days 30
python -m pytest skills/flagsmith-flag-debt-cleanup/tests -q   # fake CLI, no network
```

On Windows machines where Application Control blocks the CLI's binary, `tools/flagsmith-cli/`
runs the official Linux build in Docker. Point the script at it with
`FLAGSMITH_CLI='"C:/Program Files/Git/bin/bash.exe" tools/flagsmith-cli/flagsmith'`.
