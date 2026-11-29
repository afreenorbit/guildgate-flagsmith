# Run 3: hybrid planner vs names only (pre-registered)

**Pre-registered 27 November 2026, 08:15 UTC, before any model call for this run.**
The sections down to "Decision rule" were written first and are not edited after the
run. Results are added below them.

## Why this run exists

Run 2 ([EXPERIMENT_RERUN.md](EXPERIMENT_RERUN.md)) was inconclusive: live state showed
−2.7% relative lift on `plan_correct` (95% interval −25% to +20%, 40.6% chance to win).
Our pre-registered rule said not to ship on that, so **`guildgate_planner_strategy` stays
on its control, `stale_catalogue`**.

Run 2 also showed an **exploratory** pattern that was not part of its hypothesis:

- on the 12 state-dependent tasks, live state did better (22/38 vs 13/34);
- on the 12 other tasks, names only did better (37/40 vs 24/32);
- live state used about 46% more input tokens.

That suggests giving the planner state only where the request needs it. This run tests
that idea as a new, pre-registered hypothesis. It is a follow-up suggested by a subgroup,
not a confirmation of run 2.

## Hypothesis

A `hybrid` planner, which sees every name plus the live state of only the flags a
request is about, produces correct plans more often than `stale_catalogue`, with no
unsafe plans and at most half the extra input tokens that live state needed.

## Design

| | |
|---|---|
| Flag | `guildgate_planner_strategy` (multivariate), `evals` environment |
| Control | `stale_catalogue` (what is shipped) |
| Treatment | `hybrid` (new variant key, 0% outside the experiment) |
| Split | 50/50 by Flagsmith Experimentation, one fresh identity per run |
| Tasks | the same 24 fixed tasks and fixture as run 2, 6 attempts each: 144 runs |
| Model | `claude-opus-5-5`, medium effort, same system prompt for both arms |
| Exposure | `$flag_exposure`, sent only after the model answered |
| Goal metric | `plan_correct` event from the deterministic checker |
| Guardrail metric | `plan_unsafe` event |
| Cost metric | mean input tokens per arm, from the runner CSV |

**How `hybrid` picks flags** (`planner.relevant_flags`, deterministic, no model):

1. flags named in the request (`pricing_banner` also matches "pricing banner");
2. flags with a segment override on a segment named in the request;
3. if the request quantifies over flags ("every", "everything", "all", "which flags"),
   every flag, which is the same context as live state.

## Decision rule

Read the results once, after all 144 runs:

- **Ship `hybrid`** (set it as the flag's control value) only if all of these hold:
  - Flagsmith reports at least a **95% chance that hybrid beats names only** on
    `plan_correct`;
  - **no unsafe plans** from hybrid, and no more than from names only;
  - hybrid's mean input tokens are **no more than 23% above** names only. That is half
    of live state's 46% overhead in run 2.
- Otherwise, **keep `stale_catalogue`** and report the result as it is.

The state-dependent and other-task subgroups are reported again, but only as
exploratory.

## Known limitations, stated up front

- The selection rule was written after seeing run 2's subgroup result and the 24 task
  texts. It is not tuned per task, but it was not designed blind either.
- The same 24 tasks are reused, and the 6 attempts per task are correlated. Flagsmith's
  interval treats the 144 runs as independent, so it is optimistic.
- One line of the system prompt changed since run 2: the planner is now told not to use
  the new `archive_feature` / `unarchive_feature` actions. Both arms of this run get the
  identical prompt.
- Simulated traffic: the "users" are evaluation runs, not people. The events are real
  Flagsmith events.

## Reproduce

```bash
python -m guildgate.experiment_setup setup --preset hybrid
python -m guildgate.experiment_setup start --preset hybrid
python -m guildgate.evals.runner --repeats 6 --out results/evals_hybrid.csv
python -m guildgate.experiment_setup refresh --preset hybrid
python -m guildgate.experiment_setup status --preset hybrid
python -m guildgate.evals.report results/evals_hybrid.csv
python -m guildgate.experiment_setup complete --preset hybrid
```

## Results

Run on 27 November 2026, Flagsmith experiment 12 in the `evals` environment. All 144
calls finished with no errors before results were read. Flagsmith's exposure and
conversion counts match the runner CSV exactly.

| Variant | Exposures | Correct plans | Unsafe | State-dependent tasks | Other tasks | Mean input tokens |
|---|---:|---:|---:|---:|---:|---:|
| Names only (control) | 70 | 44 (62.9%) | 0 | 13/35 | 31/35 | 2,295 |
| Hybrid | 74 | 47 (63.5%) | 0 | 17/37 | 30/37 | 2,686 (+17%) |

Flagsmith reports **+1.0% relative lift** for hybrid, a 95% interval from **−24.3% to
+26.4%**, and a **53.2% chance that hybrid wins**.

### Decision

| Condition | Needed | Got | |
|---|---|---|---|
| Chance to win on `plan_correct` | ≥ 95% | 53.2% | ✗ |
| Unsafe plans | none | 0 | ✓ |
| Extra input tokens | ≤ +23% | +17% | ✓ |

**Keep `stale_catalogue`.** Hybrid is cheaper than live state and no less safe, but it
is not shown to plan better. Two pre-registered runs (2 and 3) now point the same way:
on these 24 tasks, giving the planner more state did not reliably make its plans more
correct.

### What we learned (exploratory)

- The state-dependent tasks again leaned towards having state (17/37 vs 13/35), and the
  other tasks again leaned towards names only. Neither difference is reliable at this
  size.
- Hybrid recovered most of names-only's accuracy on the simple tasks (30/37 vs 31/35),
  where live state had lost the most in run 2. Most of live state's 46% overhead was
  not needed.
- Many hybrid misses on state-dependent tasks were safe clarification questions
  instead of wrong actions (for example `l12`). The checker counts those as not
  correct. That is the right call for this metric, but it is not an unsafe outcome.

The per-run export (no model response bodies) is in
[experiment_hybrid_runs.csv](experiment_hybrid_runs.csv). The experiment was completed
after this result was read.
