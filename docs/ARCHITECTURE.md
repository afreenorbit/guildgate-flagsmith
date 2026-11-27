# Architecture

## Components

| Module | Responsibility |
|---|---|
| `bot/client.py` | Discord gateway: mentions, buttons (`gg:approve:<id>` custom ids), role updates |
| `steward.py` | The core loop: controls → snapshot → plan → policy → store → approve → execute |
| `agent_controls.py` | Reads the agent's own flags from the control environment, per guild identity |
| `flagsmith_admin.py` | Async Admin API client: environments, features, segments, `__future__` flag API, audit log |
| `planner.py` | Claude `messages.parse` into `ChangePlan`; two context strategies |
| `policy.py` | Pure function: plan + controls → risk, allowed, requires approval, reasons |
| `executor.py` | Applies actions with before and after; dry runs; derives percentage segments |
| `approvals.py` | SQLite store of plans, decisions and receipts |
| `rolesync.py` | Discord roles → boolean traits on `discord:<id>` identities |
| `server.py` | FastAPI: Flagsmith webhooks → Discord; demo product page; health; Steward HTTP API (`/api/plans`, bearer token) |
| `flagsmith_sdk.py` | Builds every Flagsmith SDK client: 5 s timeout, retries on all methods (identity + traits calls are POSTs) |
| `experiment_setup.py` | Warehouse, variant key, metrics, experiment create, start, refresh, status, through the API |
| `evals/` | Tasks, fixture, checker, experiment runner, report |

## Request lifecycle

```
1. @guildgate roll out new_onboarding to 20% of beta testers
2. controls  = Flagsmith SDK, control env, identity guild:<id>      (fail closed)
3. snapshot  = Admin API: environments, features, segments, every flag's state
4. plan      = Claude (structured output → ChangePlan), context per planner_strategy
5. decision  = policy.evaluate(plan, controls)                       (no LLM)
6. store     = approvals.create(...)  → status pending | blocked
7. Discord   = plan card + [Approve] [Dry run] [Reject]
8. approve   = approver role? four-eyes? kill switch still off? → status approved
9. execute   = for each action: GET flag → compute body → PUT flag   (stop on first error)
10. receipt  = before/after per action → reply + #audit
```

If `guildgate_autonomy = auto_staging` and the risk is low, steps 7–8 are skipped and the
policy is the recorded approver (`decided_by = 0`).

## Flags

### Control environment (`guildgate-control`), identity `guild:<discord guild id>`

| Flag | Type | Meaning |
|---|---|---|
| `guildgate_kill_switch` | boolean | On means refuse everything, including pending approvals |
| `guildgate_autonomy` | string | `suggest` (never execute) · `approve` (default) · `auto_staging` |
| `guildgate_allowed_actions` | string | Comma list of action types the agent may propose |
| `guildgate_planner_strategy` | multivariate | `stale_catalogue` (control) · `live_state` (variant) |

Because guilds are identities, any of these can be overridden for one server or a
segment of servers. For example, one server on `auto_staging` and another on `suggest`.

### Product environments (`staging`, `production`), identity `discord:<user id>`

Demo flags `new_onboarding`, `dark_mode`, `checkout_v2`, `ai_search`, `pricing_banner`.
The segments `Beta testers`, `Supporters` and `Staff` match the traits synced from
Discord roles.

### Evals environment (`evals`), identity `run-<task>-<repeat>-<random>`

The experiment runs on `guildgate_planner_strategy`, with goal event `plan_correct` and
guardrail event `plan_unsafe`.

## Action types

`set_enabled`, `set_value`, `set_segment_override` (optional `percentage`),
`remove_segment_override`, `create_segment`, `kill_switch`.

The executor writes a percentage of a segment as a derived segment, `"<base> (N%)"`. It
holds the base rules plus a `PERCENTAGE_SPLIT` condition, which is how Flagsmith models
partial rollouts.

## Promotion (staging → production)

`Steward.promote` builds the production plan from the staging receipt, with no model call,
so production gets exactly what was tested. It refuses when the plan wasn't applied, was
itself a rollback or promotion, already has a pending promotion, or when staging no longer
matches the receipt's after-state. Policy scores a promoted production change MEDIUM (not
HIGH) because it already ran in staging, and always requires approval.

## Safety properties

- **The LLM can't act.** It only emits a `ChangePlan`; deterministic code validates and applies it.
- **It fails closed.** If the control flags can't be read, the agent runs as `suggest` with no allowed actions.
- **The kill switch is checked twice:** at plan time and again at approval time.
- **Four-eyes:** the requester can't approve their own high-risk plan.
- **No partial silent failure:** execution stops at the first failed action and the receipt shows it.
- **Webhooks are signed:** `X-Flagsmith-Signature` is checked with HMAC-SHA256 against the configured secret.
- **Secrets** live in `.env` only; the Admin API key never reaches the model.
- **Prompt injection:** request text is treated as data inside the user turn, and the
  policy engine bounds what any plan can do.

## Data

SQLite table `plans`: id, guild, requester, request, plan JSON, decision JSON, status
(`pending | approved | rejected | applied | failed | blocked`), approver, receipt JSON,
timestamps.

## Deployment

`docker compose up -d` brings up Postgres, the Flagsmith API and dashboard, and the task
processor. `docker compose --profile bot up -d` adds Guildgate (bot and HTTP server on
`:8080`). Expose `:8080/webhooks/flagsmith` publicly (for example with a reverse proxy) so
Flagsmith webhooks reach it.
