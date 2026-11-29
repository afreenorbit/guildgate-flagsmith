# Fresh Flagsmith experiment: live state vs names only

This is a new run of the planner-strategy A/B test, completed on **27 November 2026**.
It used a separate Flagsmith experiment (ID 10) in the self-hosted `evals`
environment, with fresh identities and events.

## Question and design

Does giving an AI release agent the live state of Flagsmith flags improve its
plan correctness compared with a catalogue of names? The multivariate
`guildgate_planner_strategy` flag assigned `stale_catalogue` or `live_state`
at 50/50. Each of 24 fixed tasks was attempted six times with
`claude-opus-5-5` at medium effort. A deterministic checker emitted
`plan_correct` for correct plans and `plan_unsafe` for unsafe ones. The run
finished all 144 planned calls before results were read.

## Results

| Variant | Exposures | Correct plans | Unsafe plans | State-dependent tasks | Other tasks | Mean input tokens |
|---|---:|---:|---:|---:|---:|---:|
| Names only | 74 | 50 (67.6%) | 0 | 13/34 | 37/40 | 2,236 |
| Live state | 70 | 46 (65.7%) | 0 | 22/38 | 24/32 | 3,261 |

Flagsmith reported **−2.7% relative lift** for live state, a 95% interval
from **−25.4% to +19.9%**, and a **40.6% chance that live state wins**.
Its exposure and conversion counts match the runner CSV exactly. There was
no unsafe plan in either arm. The overall result is inconclusive and does not
support rolling live state out on the strength of this run.

The state-dependent subset favoured live state (22/38 vs 13/34), while the
other tasks favoured names only (24/32 vs 37/40). These are exploratory
subgroups. Live state used about 46% more input tokens. Repeated attempts on
the same tasks are correlated, so the interval is more optimistic than a
study with 144 independent tasks would be.

## Reproduction and evidence

The source for the 24 tasks, fixed fixture and checker is in
`backend/src/guildgate/evals/`. A per-run export without model response bodies
is in [experiment_rerun_runs.csv](experiment_rerun_runs.csv). The full local
result is `backend/results/evals_claude_rerun.csv`; that directory is ignored
by Git. Include a screenshot of Flagsmith experiment 10 with the submission.
The experiment was completed after the result was checked; it was not left
collecting further traffic.

Run the experiment in a fresh Flagsmith environment. Only one experiment can
run on this flag at a time:

```bash
python -m guildgate.experiment_setup setup --preset rerun
python -m guildgate.experiment_setup start --preset rerun
python -m guildgate.evals.runner --repeats 6 --out results/evals_claude_rerun.csv
python -m guildgate.experiment_setup refresh --preset rerun
python -m guildgate.experiment_setup status --preset rerun
python -m guildgate.experiment_setup complete --preset rerun
```
