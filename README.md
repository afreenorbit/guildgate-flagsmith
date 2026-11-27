# Guildgate

**A release agent for self-hosted Flagsmith that asks a human before it changes anything,
and is itself controlled by Flagsmith flags.**

Ask in Discord, *"@guildgate roll out new_onboarding to 20% of beta testers in staging"*.
Guildgate reads the live flags, drafts a change plan with Claude, scores the risk with
deterministic rules, and waits for a Release Captain to click **Approve**. Then it applies
the change through the Flagsmith API and posts a receipt with a **Roll back** button.

The agent's own kill switch, autonomy level, allowed actions and planning strategy are
Flagsmith flags. Which planning strategy to ship was decided by pre-registered Flagsmith
experiments.

> Toggle Wars hackathon entry, Tracks 01–04. Pitch: [docs/PITCH.md](docs/PITCH.md).

## Try it in one command

```bash
docker compose -f docker-compose.quickstart.yml up -d
```

This starts a fresh self-hosted Flagsmith (with Experimentation on Postgres) and Guildgate,
and sets everything up with no dashboard steps. A one-shot `guildgate-init` container:

- creates a local admin, organisation, project and Admin API key;
- creates Guildgate's environments, flags and segments, plus webhooks from staging and
  production;
- generates the agent token and a Release Captain approver token.

| | |
|---|---|
| Flagsmith | http://localhost:8000 |
| Guildgate console | http://localhost:8080 |
| Generated credentials | `docker compose -f docker-compose.quickstart.yml run --rm guildgate-init cat /data/quickstart.env` |

Add `ANTHROPIC_API_KEY` (or the free `GROQ_API_KEY`) and, optionally, a Discord bot token
in `.env.quickstart` to plan plain-English requests and talk to it in Discord. Without a
model key, everything else still works: approvals, policy, stale-flag cleanup and
rollbacks. Full setup: [docs/SETUP.md](docs/SETUP.md).

## Why

- **AI agents now change production config.** One bad toggle is an outage, and most
  agents have no kill switch and no second pair of eyes.
- **Open-source Flagsmith has no approval step.** Change requests are a paid feature.
- **Teams live in Discord, but flags live in a dashboard.**

## How it works

```
Discord / console / MCP agent ──► Steward ──► Flagsmith control env: kill switch, autonomy,
                                     │                                 allowed actions, strategy
                                     ├─► Flagsmith Admin API: live flags and segments
                                     ├─► Claude: request + context ──► ChangePlan (structured)
                                     ├─► Policy engine (no LLM): risk, allowed?, needs approval?
                                     ├─► Human approval: Discord role, or a captain's own token
                                     └─► Executor ──► Flagsmith ──► receipt + Roll back ──► #audit
Flagsmith webhooks ─────────────────────────────────────────────────────────────────► #audit
```

The model never calls Flagsmith. It only produces a plan; code decides and a person
approves. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Track 01: Test Something Real

Every experiment was pre-registered: hypothesis, metric and decision rule were written
before any data. Each ran as a Flagsmith experiment with real `$flag_exposure` and
conversion events, and Flagsmith's counts match our exports exactly.

| Experiment | Hypothesis | Result (Flagsmith) | Decision |
|---|---|---|---|
| [Run 2: live state vs names only](docs/EXPERIMENT_RERUN.md), 144 runs | Live flag state makes the agent's plans more correct | −2.7% lift, 40.6% chance to win | Keep names only |
| [Run 3: hybrid vs names only](docs/EXPERIMENT_HYBRID.md), 144 runs | Live state *only for the flags a request is about* helps, at ≤ +23% tokens | +1.0% lift, 53.2% chance to win, +17% tokens | Keep names only |
| [Member onboarding](docs/EXPERIMENT_ONBOARDING.md), 200 synthetic members | A guided, step-by-step first quest beats a checklist | +5.2% lift, 62.4% chance to win | Keep checklist; reorder the steps |

**What we learned.**

- Two pre-registered agent experiments (same 24 tasks, fresh identities) agree that more
  context did not reliably make the agent's plans better. So the flag stays on its control, and we didn't ship on a hunch.
- In the onboarding test, 40 of 49 guided drop-offs happened at step 1, "Pick your roles".
  The order of the steps is the problem, not the design. That is the next test.

The member "users" are Claude personas reading the real Discord card text, and are
labelled as simulated. The agent experiments' "users" are evaluation runs. Both kinds of
simulated traffic are allowed by the hackathon rules.

## Track 02: AI Agents and Feature Flags

| What judges look for | Where it is |
|---|---|
| Flagsmith CLI, API or MCP server | Flagsmith Admin API and SDK; Guildgate's own **MCP server** lets Claude Code or Cursor propose changes |
| A human approves changes | Approve button for the Release Captain role; four-eyes rule for high risk. The agent/MCP token **cannot approve, and cannot resume a halted agent** (tested) |
| Clear output | Plan card with risk and policy reasons, dry run with before/after, receipt, Roll back |
| Saves real time | 1 message + 1 click per change. Three changes took **42 dashboard actions vs 6 in Guildgate** (counted in a real Flagsmith dashboard), and 9–11 s from request to applied: [docs/TEAM_SIMULATION.md](docs/TEAM_SIMULATION.md) |

**Stale-flag cleanup.** Ask *"@guildgate which flags haven't changed in 30 days?"*. A
deterministic check (no AI) finds flags that are unchanged, have no overrides, and are in
the same state in every environment. It proposes archiving them, and a captain approves.
Flagsmith keeps serving archived flags, so nothing changes for users, and Roll back
un-archives them.

**A simulated release week** ([docs/TEAM_SIMULATION.md](docs/TEAM_SIMULATION.md)) runs
four teammates and a coding agent against the real Flagsmith. It checks 8 guard-rails, all
passing, and ends with every flag restored exactly by rollbacks.

## Track 03: Build on Open Source Flagsmith

- **One-command self-hosted stack** (above), including Experimentation on Postgres.
- **Approval gate and audit trail for open-source Flagsmith**: approvals, four-eyes,
  receipts, rollback, a "what changed in prod today?" log from Flagsmith webhooks.
- **Native Discord integration for Flagsmith itself**, open as upstream PR
  [Flagsmith/flagsmith#9150](https://github.com/Flagsmith/flagsmith/pull/9150): a
  project-level Discord webhook that posts audit-log events, with dashboard card, docs and
  100% test coverage ([docs/UPSTREAM_DISCORD_INTEGRATION.md](docs/UPSTREAM_DISCORD_INTEGRATION.md)).
- **Reusable pieces**: `flagsmith-agent-evals` (run any LLM agent's eval suite as a
  Flagsmith experiment), the MCP server, and Discord roles synced to Flagsmith traits.

## Track 04: Flagsmith Agent Skills

[`skills/flagsmith-flag-debt-cleanup/`](skills/flagsmith-flag-debt-cleanup/) is an Agent
Skill that takes an agent through a whole flag-debt cleanup with the **Flagsmith CLI**:
scan → explain → human approval (with a confirm code) → archive → verify → undo.

- It uses CLI v2 for everything: `flag list` (overrides, code references), `flagsmith api`
  for change timestamps, `feature update --archive`, and `evaluate` to prove SDKs still
  get the flag.
- It never archives without approval of the exact list, never deletes, and keeps
  protected prefixes, multivariate flags, overrides and environment differences out.
- In a measured Claude Code run, the scan used about **3× fewer input tokens and 4× fewer
  output tokens** than the same request without the skill. Without the skill, the agent
  also proposed archiving two flags that still had overrides. The skill got it right.
  Details: [docs/TRACK4_SKILL.md](docs/TRACK4_SKILL.md).

## Also included

`@guildgate doctor` / `setup` (checks and creates roles, #audit and the webhook) ·
community review (members vote, the AI revises from the top feedback) · test in staging,
then **Promote to production** · per-server autonomy (`suggest`, `approve`, `auto_staging`)
· guild lock · Questboard demo product whose features follow Discord roles · web console.
Screenshots: [`screenshots/after/`](screenshots/after/).

## Repository

```
backend/src/guildgate/
  steward.py          request → plan → policy → approval → execute (the core loop)
  planner.py          Claude/Groq planner: stale_catalogue | live_state | hybrid
  policy.py           deterministic guard-rails and risk scoring
  stale.py            stale-flag finder and cleanup plan (no AI)
  agent_controls.py   the agent's own Flagsmith flags
  executor.py         applies plans through Flagsmith's flag API, with dry runs and rollbacks
  server.py           HTTP API (agent token + approver tokens), webhooks, console
  mcp_server.py       MCP server for coding agents (propose and follow up, never approve)
  quickstart.py       one-command setup of a fresh Flagsmith
  experiment_setup.py set up, start, read and complete Flagsmith experiments
  quest.py, bot/      Discord bot and the member onboarding experiment
  evals/              flagsmith-agent-evals: tasks, checker, runner, report
backend/scripts/      simulate_team, simulate_onboarding, simulate_review, smoke tests
skills/               flagsmith-flag-debt-cleanup Agent Skill (SKILL.md, script, tests)
tools/flagsmith-cli/  the official Flagsmith CLI in Docker, for locked-down Windows machines
docs/                 experiments, team simulation, Track 04 skill, setup, testing
```

Tests: `docker compose --profile test run --rm tests` runs the unit tests plus live tests
against the compose Flagsmith. See [docs/TESTING.md](docs/TESTING.md).

## Licence

BSD-3-Clause, the same as Flagsmith.
