# Guildgate

**The AI release agent for Flagsmith that asks first.**

**The problem.** AI agents can now flip feature flags in production, and one wrong toggle is an outage. Open-source
Flagsmith has no approval step or audit log (both are paid features), so anyone, or any agent, with an API key
changes production with no second pair of eyes and no record. And the people a change affects talk in Discord, not in
a flag dashboard: three ordinary changes took us 42 dashboard actions.

**The solution.** Guildgate puts a safe, shared approval loop around every flag change, right in Discord. You ask in
plain English and Claude drafts a plan, but the model never touches Flagsmith. Plain rules score the risk, your
community votes, the AI revises the plan from their feedback, and a human Release Captain approves. Guildgate then
applies the change through Flagsmith, reads it back, and posts a receipt with one-click **Roll back**. The agent itself
runs on Flagsmith flags (kill switch, autonomy, allowed actions, planning strategy), so one toggle halts it.

**The impact.**

- **Safer releases:** no agent can change production alone. Every change is planned, checked, voted on, approved,
  audited and reversible, and the agent's own token can never approve its own work.
- **Faster for teams:** one message and one click per change instead of a dashboard hunt. Three changes went from
  42 dashboard actions to 6, and 9–11 seconds from request to applied.
- **The community has a say:** members vote on the changes that affect them, and the AI listens. In our run, 400 votes
  turned a 30% rollout into a safer 10% first step.
- **Open-source Flagsmith gets what it was missing:** approvals and an audit trail on self-hosted Flagsmith, plus a
  native Discord integration sent upstream to Flagsmith itself.

Built for **Toggle Wars, the Flagsmith Experimentation Hackathon** (WeMakeDevs × Flagsmith), covering **Tracks 01–04**.

| | |
|---|---|
| **Upstream contribution** | Native Discord integration for Flagsmith: [Flagsmith/flagsmith#9150](https://github.com/Flagsmith/flagsmith/pull/9150) |
| **Runs on** | Self-hosted, open-source Flagsmith (with Experimentation on Postgres), one `docker compose` command |
| **Talks in** | Discord (bot + slash commands), a web console, and an MCP server for coding agents |
| **Licence** | BSD-3-Clause, the same as Flagsmith |

![Guildgate in Discord: a plan, a community vote and an approval](screenshots/readme/discord-05-applied.jpg)

---

## The problem

**AI agents now change production config.** Coding agents can call APIs and CLIs, including feature-flag APIs. One
wrong toggle at 3 a.m. is an outage, and most agents have no kill switch and no second pair of eyes.

**Open-source Flagsmith has no approval step.** Change requests and the audit log are paid features. On a self-hosted,
open-source install, anyone (or any agent) with an API key changes production directly, and there's no history page to
see who did what:

![The Audit Log page in open-source Flagsmith: an Enterprise feature](screenshots/readme/flagsmith-09-audit-log-enterprise.jpg)

**Your community lives in Discord, not in a flag dashboard.** Open-source projects, game studios and dev-tool
communities decide things together in Discord, but flags live in a dashboard most members never open. In a real
Flagsmith dashboard, **three ordinary changes took 42 dashboard actions**. In Guildgate they took 6 (one message and
one click each), and 9–11 seconds from request to applied ([docs/TEAM_SIMULATION.md](docs/TEAM_SIMULATION.md)).

## What Guildgate does

- **Ask in Discord.** *"@Guildgate roll out new_onboarding to 30% of beta testers in staging."* Claude reads the live
  flags and segments and returns a structured plan. **The model never calls Flagsmith**: it only writes the plan.
- **Plain rules score the risk.** A deterministic policy engine (no AI) decides the risk, whether the action is allowed,
  and who has to approve. High-risk plans need four eyes: the requester can't approve their own.
- **The community votes.** With community review on, members vote *Looks good* or *Change required* and say what to
  change. The verdict is computed from the votes (quorum and approval share are a Flagsmith flag value), not by a model.
- **The AI revises from the feedback.** If the vote fails, the captain presses **Revise with AI**: the new plan cites
  the feedback it acted on and the feedback it didn't, and goes back to a vote.
- **A human approves; Guildgate applies and reads back.** Changes go through Flagsmith's API, are read back from
  Flagsmith, and land in a receipt with **Roll back** and **Promote to production** (test in staging first, then promote
  exactly what you tested).
- **Everything is audited.** Flagsmith's signed webhooks feed an `#audit` channel and a "what changed in prod today?"
  log, which open-source Flagsmith doesn't have.
- **The agent is on a Flagsmith leash.** Flip `guildgate_kill_switch` and the next request is refused before any model
  call. The agent's own token (and the MCP server's) can propose but **can never approve**, reject, or resume a halted
  agent (tested).

## How it works, in Discord

A real run on our server: a request, a community vote of 400 members, an AI revision, a second vote, an approval.

| | |
|---|---|
| ![Plan 08017085 in Discord: new_onboarding ON for 30% of beta testers in staging, with vote buttons](screenshots/readme/discord-01-plan.jpg) | ![Round 1: 162 looks good, 238 change required, 40%; top feedback: start smaller](screenshots/readme/discord-02-vote-round1.jpg) |
| **1. Ask.** Claude posts a plan: what changes, the risk, the autonomy level, and vote buttons | **2. Vote.** 400 members, 40% looks good (the rule needs 60%). Top feedback: *start smaller* (150 votes) |
| ![Plan e490ba83: revised by AI to 10% first, citing the 150 votes it acted on](screenshots/readme/discord-03-revised-by-ai.jpg) | ![Round 2: 322 looks good, 78 change required, 80%; the captain may apply it](screenshots/readme/discord-04-vote-round2.jpg) |
| **3. Revise with AI.** 30% ->10% first; it says which feedback it used and which it didn't | **4. Vote again.** 80% looks good, quorum met: Approve unlocks |
| ![Done in staging: plan e490ba83, with Roll back and Promote to production](screenshots/readme/discord-05-applied.jpg) | ![#audit: the receipt and Flagsmith's webhook, before and after](screenshots/readme/discord-06-audit.jpg) |
| **5. Applied.** Read back from Flagsmith; Roll back or Promote to production | **6. Audited.** `#audit` gets the receipt and Flagsmith's webhook: before (none) ->after (ON) |
| ![Kill switch on: Guildgate is halted, nothing was planned](screenshots/readme/discord-07-kill-switch-halted.jpg) | ![Flagsmith's own Discord integration posting audit-log events](screenshots/readme/discord-08-native-integration.jpg) |
| **Kill switch.** One Flagsmith flag halts the agent before any model call | **Upstream.** Flagsmith's native Discord integration (our PR #9150) posting audit-log events |

## Built on Flagsmith

Guildgate is only possible because Flagsmith is open source, self-hostable and API-first. Every piece of state the
agent depends on, including the agent's own controls, lives in Flagsmith.

```
Discord / console / MCP agent ──► Steward ──► Flagsmith control env: kill switch, autonomy,
                                     │                                 allowed actions, strategy
                                     ├─► Flagsmith Admin API: live flags and segments
                                     ├─► Claude: request + context ──► ChangePlan (structured)
                                     ├─► Policy engine (no LLM): risk, allowed?, needs approval?
                                     ├─► Community vote, then a human approval
                                     └─► Executor ──► Flagsmith ──► read back, receipt + Roll back ──► #audit
Flagsmith webhooks (signed) ────────────────────────────────────────────────────────────────────► #audit
```

| Flagsmith feature | What Guildgate does with it | Why it matters |
|---|---|---|
| **Feature flags with values (remote config)** | The agent's controls are flags in a `guildgate-control` environment: `guildgate_kill_switch`, `guildgate_autonomy` (`suggest` / `approve` / `auto_staging`), `guildgate_allowed_actions`, `guildgate_planner_strategy`, `guildgate_community_review` (`{"quorum": 300, "approve_share": 0.6}`) | You govern the AI with the same tool you govern your product with. Halting the agent is one toggle, with no deploy and no model call. |
| **Environments** | `staging`, `production`, `guildgate-control`, `evals`, `onboarding-sim` | Changes go to staging first; **Promote to production** copies exactly what was tested. |
| **Segments + percentage overrides** | Rollouts like "30% of beta testers" become segment overrides with a percentage | Gradual rollouts from one sentence in Discord. |
| **Identities + traits** | Discord roles sync to traits on `discord:<id>` identities; segments are built on them | Discord roles change what the product shows each member (the Questboard demo). |
| **Admin API** | Reads live flags, segments and overrides; applies plans; reads every change back | The model never touches Flagsmith: code applies, and verifies against Flagsmith's own state. |
| **Server-side SDK** | Evaluates the agent's control flags on every request (cached for 3 s) | The kill switch and autonomy take effect within seconds. |
| **Webhooks (signed)** | Staging and production webhooks feed `#audit` and the change log | An audit trail for open-source Flagsmith, where the audit log page is Enterprise. |
| **Experimentation** | Multivariate flags, metrics and experiments decided the planner strategy and the onboarding design | Shipping decisions came from pre-registered experiments, not hunches. |
| **Flagsmith CLI v2** | The Track 04 Agent Skill does a whole flag-debt cleanup with it | Agents can clean up flags safely, with a human approving the exact list. |
| **Open source** | We added a native Discord integration to Flagsmith itself (PR #9150) | Every Flagsmith user, Cloud or self-hosted, can post audit events to Discord with a webhook URL. |

### Every part of Flagsmith we used, and how

**Feature flags**
- Product flags that Guildgate changes from Discord: `new_onboarding`, `dark_mode`, `ai_search`, `checkout_v2`,
  `pricing_banner`, plus `legacy_banner` and `old_checkout_flow`, which the Track 04 skill cleans up.
- The agent's own controls are flags too, in a separate `guildgate-control` environment: `guildgate_kill_switch`,
  `guildgate_autonomy`, `guildgate_allowed_actions`, `guildgate_community_review` and `guildgate_planner_strategy`
  ([`agent_controls.py`](backend/src/guildgate/agent_controls.py)). Turning on `guildgate_kill_switch` halts the agent
  within seconds.
- Stale flags are archived, never deleted. Flagsmith keeps serving archived flags, so users see no change, and Roll back
  un-archives them ([`stale.py`](backend/src/guildgate/stale.py)).

| | |
|---|---|
| ![Staging flags in Flagsmith, with segment overrides](screenshots/readme/flagsmith-03-staging-flags.jpg) | ![guildgate_kill_switch turned on in Flagsmith](screenshots/readme/flagsmith-02-kill-switch-on.jpg) |
| **Product flags** in staging, with overrides created through Guildgate | **Agent controls as flags:** the kill switch turned on |

**Segments**
- Discord roles become Flagsmith segments: **Beta testers**, **Supporters** and **Staff**, built on traits synced from
  roles ([`rolesync.py`](backend/src/guildgate/rolesync.py)).
- A request like "30% of beta testers" becomes a percentage segment (for example **Beta testers (10%)**, created by
  Guildgate) with a segment override on the flag ([`executor.py`](backend/src/guildgate/executor.py)).
- Questboard, the demo product, asks Flagsmith for each member's flags, so roles change what each member sees: dark
  mode for Staff, AI search for Beta testers, and so on.

| | |
|---|---|
| ![Segments synced from Discord roles, and percentage segments](screenshots/readme/flagsmith-04-segments-from-discord-roles.jpg) | ![Roles toggled in the console; Questboard shows dark mode and AI search](screenshots/readme/console-02-members-questboard.jpg) |
| **Segments** synced from Discord roles, plus percentage segments Guildgate created | **Segments in action:** roles → traits → segments → what Questboard shows |

**Remote config** (flag values)
- `guildgate_autonomy` holds `suggest`, `approve` or `auto_staging`.
- `guildgate_allowed_actions` holds the list of actions the agent may propose.
- `guildgate_community_review` holds the vote rule as JSON: `{"quorum": 300, "approve_share": 0.6}`.
- `guildgate_planner_strategy` holds the planner variant: `stale_catalogue`, `live_state` or `hybrid`.
- Plans can also set a value, as in "change the pricing banner to *Black Friday: 30% off*" for `pricing_banner`.

![guildgate-control environment: flag values for autonomy, allowed actions, community review and planner strategy](screenshots/readme/flagsmith-01-agent-controls.jpg)
**Remote config:** the agent's settings are flag values (`"approve"`, the vote-rule JSON, `"live_state"`)

**Experimentation (A/B tests)**
- Multivariate flags with a variant per arm: `quest_onboarding` (`checklist` / `guided`) and
  `guildgate_planner_strategy` (`stale_catalogue` / `live_state` / `hybrid`).
- Experiments in their own environments (`onboarding-sim`, `evals`), with goal metrics `first_quest_completed` and
  `plan_correct`, and `plan_unsafe` as a guardrail.
- Exposure (`$flag_exposure`) and conversion events sent through Flagsmith, then read back as lift, a 95% interval and
  a chance to win ([`experiment_setup.py`](backend/src/guildgate/experiment_setup.py)).
- Three completed experiments decided real choices: #13 (onboarding), and #10 and #12 (planner). See
  [Track 01](#track-01-test-something-real).

| | |
|---|---|
| ![Experiment 13: guided vs checklist, +5.2%, 62% chance to win](screenshots/readme/flagsmith-06-experiment-onboarding.jpg) | ![Experiment 12: hybrid vs names only, +1.0%, 53% chance to win](screenshots/readme/flagsmith-07-experiment-planner.jpg) |
| **Experiment #13:** onboarding, 200 members, +5.2% lift, 62% chance to win | **Experiment #12:** planner, 144 runs, +1.0% lift, 53% chance to win |

**Flagsmith API**
- Admin API ([`flagsmith_admin.py`](backend/src/guildgate/flagsmith_admin.py)): environments, features, feature
  states, segments, segment overrides, identities and traits, webhooks and experiments.
- The executor applies every change through the API and reads it back to write the receipt. Roll back uses the saved
  "before" state.
- The server-side SDK ([`flagsmith_sdk.py`](backend/src/guildgate/flagsmith_sdk.py)) reads the agent's control flags
  and each member's flags for Questboard.
- Signed environment webhooks feed `#audit` and the "what changed in prod today?" log
  ([`changelog.py`](backend/src/guildgate/changelog.py)).

| | |
|---|---|
| ![A plan applied through the API, with the receipt read back from Flagsmith](screenshots/readme/console-03-plan-receipt.jpg) | ![Flagsmith webhook posted to #audit with before and after](screenshots/readme/discord-06-audit.jpg) |
| **API:** a plan applied and read back from Flagsmith, ready to Roll back | **Webhooks:** Flagsmith's signed webhook in `#audit`, before → after |

**Flagsmith CLI** (v2)
- The Track 04 Agent Skill ([`skills/flagsmith-flag-debt-cleanup/`](skills/flagsmith-flag-debt-cleanup/)) runs the
  whole cleanup with the CLI:
  - `flag list` gives override counts and code references.
  - `flagsmith api` gives per-state change timestamps.
  - `feature update --archive` archives a flag.
  - `feature list --include-archived` verifies the archive.
  - `evaluate` proves SDKs still get the flag.
- [`tools/flagsmith-cli/`](tools/flagsmith-cli/) runs the official CLI in Docker, for machines where the binary is
  blocked.

![Claude Code running the flag-debt Agent Skill with the Flagsmith CLI](screenshots/readme/cli-01-agent-skill-run.jpg)
**CLI:** the Agent Skill scans with the Flagsmith CLI, waits for a human, archives and verifies

**Self-hosted Flagsmith**
- Everything runs on self-hosted, open-source Flagsmith 2.294.0 in Docker: the API, the task processor and Postgres,
  with Experimentation on Postgres ([`docker-compose.quickstart.yml`](docker-compose.quickstart.yml)).
- One command creates the admin, organisation, project, API key, environments, flags, segments, webhooks and tokens
  ([`quickstart.py`](backend/src/guildgate/quickstart.py)).
- Guildgate adds what open-source Flagsmith is missing (approvals and an audit trail). Our Discord integration for
  Flagsmith itself is open upstream as [Flagsmith/flagsmith#9150](https://github.com/Flagsmith/flagsmith/pull/9150).

| | |
|---|---|
| ![docker compose quickstart: self-hosted Flagsmith and Guildgate in one command](screenshots/readme/selfhosted-01-quickstart.jpg) | ![Flagsmith/flagsmith#9150: add Discord audit log integration](screenshots/readme/upstream-pr-9150.jpg) |
| **Self-hosted:** one command brings up Flagsmith, Experimentation on Postgres and Guildgate | **Open source:** our Discord integration, upstream in Flagsmith |

### In the Flagsmith dashboard

| | |
|---|---|
| ![guildgate-control: the agent's kill switch, autonomy, allowed actions, community review and planner strategy as flags](screenshots/readme/flagsmith-01-agent-controls.jpg) | ![guildgate_kill_switch turned on in Flagsmith](screenshots/readme/flagsmith-02-kill-switch-on.jpg) |
| **Agent controls are flags** in the `guildgate-control` environment | **Kill switch on:** the agent halts within seconds |
| ![Staging flags with segment overrides created by Guildgate](screenshots/readme/flagsmith-03-staging-flags.jpg) | ![Segments synced from Discord roles, and percentage segments created by Guildgate](screenshots/readme/flagsmith-04-segments-from-discord-roles.jpg) |
| **Staging flags:** overrides created through Guildgate | **Segments:** synced from Discord roles, plus percentage segments Guildgate created |
| ![Identities named discord:<member id>](screenshots/readme/flagsmith-05-identities.jpg) | ![Flagsmith experiment: guided first quest vs checklist, +5.2%, 62% chance to win](screenshots/readme/flagsmith-06-experiment-onboarding.jpg) |
| **Identities:** one per Discord member, with role traits | **Experiment #13:** guided quest vs checklist, 200 members, +5.2% lift, 62% chance to win |
| ![Flagsmith experiment: hybrid planner vs names only, +1.0%, 53% chance to win](screenshots/readme/flagsmith-07-experiment-planner.jpg) | ![Experiments list in the onboarding-sim environment](screenshots/readme/flagsmith-08-experiments.jpg) |
| **Experiment #12:** hybrid planner +1.0%, 53%: below our 95% bar, so the control stays | **Experiments** run on self-hosted Flagsmith with Postgres |

## Track 01: Test Something Real

Every experiment was pre-registered: hypothesis, metric and decision rule were written before any data. Each ran as a
Flagsmith experiment with real `$flag_exposure` and conversion events, and Flagsmith's counts match our exports exactly.

| Experiment | Hypothesis | Result (Flagsmith) | Decision |
|---|---|---|---|
| [Run 2: live state vs names only](docs/EXPERIMENT_RERUN.md), 144 runs | Live flag state makes the agent's plans more correct | −2.7% lift, 40.6% chance to win | Keep names only |
| [Run 3: hybrid vs names only](docs/EXPERIMENT_HYBRID.md), 144 runs | Live state *only for the flags a request is about* helps, at ≤ +23% tokens | +1.0% lift, 53.2% chance to win, +17% tokens | Keep names only |
| [Member onboarding](docs/EXPERIMENT_ONBOARDING.md), 200 synthetic members | A guided, step-by-step first quest beats a checklist | +5.2% lift, 62.4% chance to win | Keep checklist; reorder the steps |

**What we learned.**

- Two pre-registered agent experiments (same 24 tasks, fresh identities) agree that more context did not reliably make
  the agent's plans better. So the flag stays on its control, and we didn't ship on a hunch.
- In the onboarding test, 40 of 49 guided drop-offs happened at step 1, "Pick your roles". The order of the steps is the
  problem, not the design. That is the next test.

The member "users" are Claude personas reading the real Discord card text, and are labelled as simulated. The agent
experiments' "users" are evaluation runs. Both kinds of simulated traffic are allowed by the hackathon rules.

| | |
|---|---|
| ![Members and demo app: Discord roles toggled, Questboard shows dark mode and AI search](screenshots/readme/console-02-members-questboard.jpg) | ![Guildgate console overview](screenshots/readme/console-01-overview.jpg) |
| **Role sync:** roles ->traits ->segments ->what Questboard shows | **Console:** agent status, plans, changes, experiments and health |

## Track 02: AI Agents and Feature Flags

| What judges look for | Where it is |
|---|---|
| Flagsmith CLI, API or MCP server | Flagsmith Admin API and SDK; Guildgate's own **MCP server** lets Claude Code or Cursor propose changes |
| A human approves changes | Approve button for the Release Captain role; four-eyes rule for high risk; community review before approval. The agent/MCP token **cannot approve, and cannot resume a halted agent** (tested) |
| Clear output | Plan card with risk and policy reasons, dry run with before/after, receipt, Roll back |
| Saves real time | 1 message + 1 click per change. Three changes took **42 dashboard actions vs 6 in Guildgate** (counted in a real Flagsmith dashboard), and 9–11 s from request to applied: [docs/TEAM_SIMULATION.md](docs/TEAM_SIMULATION.md) |

**Stale-flag cleanup.** Ask *"@guildgate which flags haven't changed in 30 days?"*. A deterministic check (no AI) finds
flags that are unchanged, have no overrides, and are in the same state in every environment. It proposes archiving
them, and a captain approves. Flagsmith keeps serving archived flags, so nothing changes for users, and Roll back
un-archives them.

**A simulated release week** ([docs/TEAM_SIMULATION.md](docs/TEAM_SIMULATION.md)) runs four teammates and a coding agent
against the real Flagsmith. It checks 8 guard-rails, all passing, and ends with every flag restored exactly by
rollbacks.

![A plan in the console: the AI's revision, the changes, and the receipt read back from Flagsmith](screenshots/readme/console-03-plan-receipt.jpg)

## Track 03: Build on Open Source Flagsmith

- **One-command self-hosted stack** (below), including Experimentation on Postgres.
- **Approval gate and audit trail for open-source Flagsmith**: community review, approvals, four-eyes, receipts,
  rollback, and a "what changed in prod today?" log from Flagsmith webhooks.
- **Native Discord integration for Flagsmith itself**, open as upstream PR
  [Flagsmith/flagsmith#9150](https://github.com/Flagsmith/flagsmith/pull/9150): a project-level Discord webhook that
  posts audit-log events, with a dashboard card, docs and 100% test coverage
  ([docs/UPSTREAM_DISCORD_INTEGRATION.md](docs/UPSTREAM_DISCORD_INTEGRATION.md)).
- **Reusable pieces**: `flagsmith-agent-evals` (run any LLM agent's eval suite as a Flagsmith experiment), the MCP
  server, and Discord roles synced to Flagsmith traits.

![Flagsmith/flagsmith#9150: add Discord audit log integration, open](screenshots/readme/upstream-pr-9150.jpg)

## Track 04: Flagsmith Agent Skills

[`skills/flagsmith-flag-debt-cleanup/`](skills/flagsmith-flag-debt-cleanup/) is an Agent Skill that takes an agent
through a whole flag-debt cleanup with the **Flagsmith CLI**: scan ->explain ->human approval (with a confirm code) →
archive ->verify ->undo.

- It uses CLI v2 for everything: `flag list` (overrides, code references), `flagsmith api` for change timestamps,
  `feature update --archive`, and `evaluate` to prove SDKs still get the flag.
- It never archives without approval of the exact list, never deletes, and keeps protected prefixes, multivariate flags,
  overrides and environment differences out.
- In a measured Claude Code run, the scan used about **3× fewer input tokens and 4× fewer output tokens** than the same
  request without the skill. Without the skill, the agent also proposed archiving two flags that still had overrides.
  The skill got it right. Details: [docs/TRACK4_SKILL.md](docs/TRACK4_SKILL.md).

## Try it in one command

```bash
docker compose -f docker-compose.quickstart.yml up -d
```

This starts a fresh self-hosted Flagsmith (with Experimentation on Postgres) and Guildgate, and sets everything up with
no dashboard steps. A one-shot `guildgate-init` container:

- creates a local admin, organisation, project and Admin API key;
- creates Guildgate's environments, flags and segments, plus webhooks from staging and production;
- generates the agent token and a Release Captain approver token.

| | |
|---|---|
| Flagsmith | http://localhost:8000 |
| Guildgate console | http://localhost:8080 |
| Generated credentials | `docker compose -f docker-compose.quickstart.yml run --rm guildgate-init cat /data/quickstart.env` |

Add `ANTHROPIC_API_KEY` (or the free `GROQ_API_KEY`) and, optionally, a Discord bot token in `.env.quickstart` to plan
plain-English requests and talk to it in Discord. Without a model key, everything else still works: approvals, policy,
stale-flag cleanup and rollbacks. Full setup: [docs/SETUP.md](docs/SETUP.md).

## Also included

`@guildgate doctor` / `setup` (checks and creates roles, #audit and the webhook) · test in staging, then **Promote to
production** · per-server autonomy (`suggest`, `approve`, `auto_staging`) · guild lock · Questboard demo product whose
features follow Discord roles · web console.

## Repository

```
backend/src/guildgate/
  steward.py          request ->plan ->policy ->approval ->execute (the core loop)
  planner.py          Claude/Groq planner: stale_catalogue | live_state | hybrid
  policy.py           deterministic guard-rails and risk scoring
  review.py           community review: votes, quorum, verdict (no AI)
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

Tests: `docker compose --profile test run --rm tests` runs the unit tests plus live tests against the compose
Flagsmith. See [docs/TESTING.md](docs/TESTING.md).

## Licence

BSD-3-Clause, the same as Flagsmith.
