# Track 01 experiments

All three were pre-registered: hypothesis, metric and decision rule were written down
before the run. Each ran as a Flagsmith experiment, and Flagsmith's counts match the
exports here exactly.

| Experiment | Flagsmith | Result | Decision |
|---|---|---|---|
| [Run 2: live state vs names only](EXPERIMENT_RERUN.md) | experiment 10, `evals` | −2.7% lift, 40.6% chance to win | keep `stale_catalogue` |
| [Run 3: hybrid vs names only](EXPERIMENT_HYBRID.md) | experiment 12, `evals` | +1.0% lift, 53.2% chance to win | keep `stale_catalogue` |
| [Member onboarding (synthetic members)](EXPERIMENT_ONBOARDING.md) | experiment 13, `onboarding-sim` | +5.2% lift, 62.4% chance to win | keep `checklist`; reorder steps next |

Exports: [run 2](experiment_rerun_runs.csv), [run 3](experiment_hybrid_runs.csv),
[onboarding members](experiment_onboarding_members.csv).
