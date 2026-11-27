# Pitch

## One line

**Guildgate puts AI on a leash made of feature flags: your team asks for flag changes in
plain English in Discord, an agent plans them, a human approves them, and Flagsmith
controls the agent itself.**

## The 30-second version

AI agents are starting to change production config: coding agents, chat-ops bots, "just
let Claude flip it". Each of those is one bad toggle away from an outage, and most teams
have no approval step. Open-source Flagsmith doesn't include change requests at all.
Guildgate is a Discord-native release agent for self-hosted Flagsmith. You ask in plain
English. It reads the live state of your flags, drafts a precise change plan, explains
the risk, and only acts when a release captain clicks Approve. The agent's own kill
switch, autonomy and permissions are Flagsmith flags. Its planning strategy was picked by
a real Flagsmith experiment.

## The problem

1. **Agents act without guard-rails.** The industry's own talks and vendor launches in
   2025–26 converge on one idea: *agents need feature flags*. That means a kill switch,
   tool permissions and an autonomy level. In practice most agents still run with none.
   The widely reported 2025 incident of a coding agent deleting a production database had
   no kill switch to stop it.
2. **Flag changes are risky and under-governed.** Flags are a top cause of
   self-inflicted incidents (Knight Capital is the canonical worst case). Approvals are an
   enterprise upsell: open-source Flagsmith has no change requests, and identity overrides
   skip approvals even on paid plans.
3. **Flags are disconnected from where teams work.** Product, community and support
   people live in Discord, but changing a flag means a dashboard, permissions and knowing
   the exact flag and segment names. Discord roles such as "Beta Tester" mean nothing to
   the product.
4. **Nobody measures whether their AI agent is any good.** Teams tweak prompts on vibes.
   Experimentation tools are pointed at humans, never at the agent.

## The solution

| Piece | What it does | Why it matters |
|---|---|---|
| **Steward agent** | `@guildgate <request>` creates a structured ChangePlan (Claude structured outputs, from the live Flagsmith state) | No dashboard spelunking; precise, reviewable diffs |
| **Policy engine** | Deterministic rules: protected environments, rollout size, allowed actions | The LLM proposes, code decides |
| **Human approval** | Approve / Dry run / Reject buttons, approver role, four-eyes for high risk | An approval gate for open-source Flagsmith |
| **Agent leash** | Kill switch, autonomy (`suggest` → `approve` → `auto_staging`), allowed actions, per server | Stop or limit the agent instantly from Flagsmith |
| **Receipts and audit** | Before and after for every action; Flagsmith webhooks to `#audit` | Every change is visible, including dashboard changes |
| **Role sync** | Discord roles become Flagsmith traits, which feed segments | Granting a role in Discord changes the product |
| **Agent evals as experiments** | Each eval run is an identity; the variant comes from a flag; correctness is a conversion | Pick the agent's strategy with data, then ship it with the same flag |

## How we're different

| | LaunchDarkly Release Autopilot | Flagsmith MCP / CLI | Slack/Discord webhook bots | AI Discord server builders | **Guildgate** |
|---|---|---|---|---|---|
| Natural-language flag changes | ✅ | ✅ (in an IDE) | ❌ | ❌ | ✅ in Discord |
| Human approval for agent changes | ✅ (paid) | ❌ | ❌ | partly | ✅ open source |
| Agent's own kill switch and autonomy as flags | ❌ | ❌ | ❌ | ❌ | ✅ |
| Works with self-hosted open source | ❌ | ✅ | ✅ | n/a | ✅ |
| Discord roles drive product features | ❌ | ❌ | ❌ | ❌ | ✅ |
| Agent quality measured with a real experiment | ❌ | ❌ | ❌ | ❌ | ✅ |
| Cost | enterprise | free | free | free | free, BSD-3 |

**In one sentence:** others give agents access to flags; Guildgate also puts the agent
itself behind flags, and proves with an experiment which agent to ship.

## Why it's good

- **Flagsmith is essential to how it works, not decoration.** Remove Flagsmith and nothing
  works. It uses flags, multivariate flags, segments, identities, traits, Experimentation,
  the Admin API, webhooks and self-hosting.
- **It's safe by design.** The model never calls Flagsmith directly. Plans are data;
  policy is code; humans approve; the kill switch is checked at plan time and again at
  approval time; if Flagsmith is unreachable the agent fails closed to suggest-only.
- **It's honest.** Every plan comes with a dry run, every change with a receipt.
  The experiment is pre-registered, with its hypothesis, metric and sample size written
  down before the run.
- **It's reusable.** One `docker compose up`. `flagsmith-agent-evals` works for any agent.
  The Discord audit integration is an open upstream PR to Flagsmith
  ([#9150](https://github.com/Flagsmith/flagsmith/pull/9150)).

## Impact: who it helps

- **Small product teams on open-source Flagsmith:** they get approvals, an audit trail and
  a kill switch without buying an enterprise plan.
- **Community-led products (dev tools, AI apps, indie games):** betas and early access
  driven by Discord roles, no spreadsheets or manual key handling.
- **Teams adopting AI agents:** a working reference for how to run an agent safely (a
  leash, approvals, receipts) and how to measure it.
- **The Flagsmith ecosystem:** a Discord integration (none exists today), a reusable
  agent-evals pattern for Experimentation, and a starter stack.

## Why now

- Flagsmith shipped an MCP server (Nov 2025) and Experimentation (beta, 2026). Agents
  can now reach flags, and flags can now measure outcomes. Guildgate connects the two.
- LaunchDarkly's Release Autopilot (Nov 2026) shows the market wants AI release control.
  Nobody offers it open source and self-hosted.
- Discord has 200M+ monthly users, and it's where many product communities live.

## What we'll show

A two-minute demo: a request in Discord, a plan card, an approval, a receipt, and a
role grant that turns on a beta in the product. Then the kill switch flipped in Flagsmith
stops the agent mid-conversation. Finally the experiment results screen, and the winning
strategy rolled out with the same flag.
