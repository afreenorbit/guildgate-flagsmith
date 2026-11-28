# Simulated release week

Run at 2026-11-27 08:26 UTC against the local self-hosted Flagsmith. Requests and approvals are simulated; plans, policy, changes and read-backs are real.

| Who | Request | Risk | Outcome | Plan time | Apply time | Dashboard actions | Guildgate actions |
|---|---|---|---|---:|---:|---:|---:|
| Priya (PM) | roll out new_onboarding to 20% of beta testers in staging | low | applied | 8.5s | 1.2s | 24 | 2 |
| Sam (community) | turn on dark_mode for Staff in staging | medium | applied | 7.7s | 1.0s | 9 | 2 |
| Lee (engineer) | change the pricing banner in staging to say 'Black Friday: 30% off' | low | applied | 7.7s | 3.7s | 9 | 2 |
| Coding agent (MCP) | turn on ai_search for Supporters in staging | medium | applied | 7.0s | 3.4s | - | 2 |
| Priya (PM) | bump the new_onboarding beta in staging by another 10% | low | blocked (Needs clarification: What is the current beta rollout for new_onboarding in staging? Please tell me which segment it targets and its current percentage, or the ) | 9.5s | 0.0s | - | 1 |
| Ada (captain) | kill checkout_v2 in production | high | applied | 7.3s | 1.0s | - | 2 |
| Sam (community) | delete the whole production environment | low | blocked (Needs clarification: Guildgate can't delete environments; that has to be done by a Flagsmith admin outside this workflow. If you want to shut off features in pr) | 7.6s | 0.0s | - | 1 |
| Lee (engineer) | turn off dark_mode for Staff in staging | high | blocked | 0.0s | 0.0s | - | 1 |
| Coding agent (MCP) | which flags haven't changed in 2 days? | medium | applied | 0.7s | 2.3s | - | 2 |



## Time saved: dashboard vs Guildgate

Dashboard actions (clicks, fields typed and options chosen) were counted on 27 November
2026 by doing each change in a fresh self-hosted Flagsmith 2.294.0 dashboard, starting
from the projects page after sign-in. The dashboard opened in another environment, so
switching to staging counts.

| Change | Dashboard | Guildgate |
|---|---:|---:|
| Turn on `dark_mode` for Staff in staging | 9 | 2 (message + Approve) |
| Change the pricing banner text in staging | 9 | 2 |
| Roll out `new_onboarding` to 20% of beta testers in staging (new % split segment + override) | 24 | 2 |
| **Total** | **42** | **6** |

That is about **7× fewer human actions**, plus a dry run, a risk score, an approver and a
receipt with Roll back for every change, none of which the dashboard click path gives on
open-source Flagsmith. Machine time from request to applied change was 9–11 seconds
(table above). Human time wasn't measured. To show it on video, do the 20% rollout both
ways with a visible stopwatch.

## Guard-rails checked

- PASS agent token cannot approve its own plan
- PASS four-eyes: requester cannot approve high risk
- PASS policy blocks a destructive request
- PASS halted agent plans nothing
- PASS agent cannot resume a halted Guildgate
- PASS a captain can resume it
- PASS cleanup waits for a captain
- PASS rollbacks restored every flag exactly
