# Testing and verification

## Current automated verification

On 27 November 2026, `docker compose --profile test run --rm tests` passed:
**203 tests passed in 204 seconds** against the local self-hosted Flagsmith stack.
The run includes the backend unit tests and live Flagsmith tests. It covers approver
tokens (the agent token cannot approve, reject, revise, resume a halted agent or change
autonomy), the stale-flag finder, its policy rules and rollback, and the hybrid planner.
A live test checks that no flag with segment overrides is ever called stale.

The Track 04 skill has its own tests: `python -m pytest skills/flagsmith-flag-debt-cleanup/tests`
passed 3 tests with a fake CLI. It was also run end to end with the real Flagsmith CLI v2
and with Claude Code; see [TRACK4_SKILL.md](TRACK4_SKILL.md).

Also verified on the same day:

- **Quickstart:** `docker-compose.quickstart.yml` was brought up from empty volumes. The
  init container created the admin, organisation, project, key, flags and webhooks. Then
  a stale-flag cleanup was proposed, refused for the agent token (403), approved with the
  generated captain token and rolled back, and a signed Flagsmith webhook reached
  Guildgate.
- **Discord:** `@Guildgate which flags haven't changed in 2 days?` in the test server
  posted the archive plan card (medium risk, pending, community review gating Approve).
- **Simulated release week:** [TEAM_SIMULATION.md](TEAM_SIMULATION.md), with 8 of 8
  guard-rails passing and every flag restored by rollbacks.
- **Dashboard comparison:** three of those changes were made by hand in a fresh
  Flagsmith 2.294.0 dashboard, counting every action: 42 actions, against 6 in Guildgate.

This does not replace a manual check of the full Discord journey or of the native
integration in the Flagsmith checkout.

## Track 01 experiments

See [EXPERIMENT.md](EXPERIMENT.md): run 2 (live state), run 3 (hybrid) and the member
onboarding simulation. Each was pre-registered, and for each, Flagsmith's exposure and
conversion counts match the exported CSV.

## Manual checks for the demo

In a test server, propose a flag change, inspect its dry run, let a Release
Captain approve it, verify the value in Flagsmith, and roll back from the
receipt. Flip the kill switch and confirm that a new request is blocked. If
community review is shown, label simulated votes as simulation data.

The web console approval API accepts a caller-supplied approver ID, so use
Discord's role-checked approval path to demonstrate human approval. The
member quest experiment needs counted member events before presenting a result.

## Flagsmith API note

When setting a multivariate option key, the setup code sends the complete
option with `PUT`. A partial `PATCH` caused a server error in the local
Flagsmith instance. This behaviour has not been retested in the current pass.

## Reproduce the suite

```powershell
docker compose up -d
docker compose --profile test run --rm tests
```
