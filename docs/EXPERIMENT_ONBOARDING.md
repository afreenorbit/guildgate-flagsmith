# Member onboarding: guided quest vs checklist (synthetic members, pre-registered)

**Pre-registered 27 November 2026, before the main run.** A 12-member rehearsal without
Flagsmith (`--dry`) was used only to fix the script's wording. Its results are not
counted. The sections down to "Decision rule" are not edited after the run.

## Question

When a new member joins a product's Discord, does showing the first quest **one step at
a time** (`guided`) get more people to finish it than showing **all three steps at once**
(`checklist`)?

## Hypothesis

Members shown the guided quest complete it more often than members shown the checklist.
This is the hypothesis stored on the Flagsmith experiment (`experiment_setup.MEMBER`).

## Design

| | |
|---|---|
| Flag | `quest_onboarding` (multivariate) in its own `onboarding-sim` environment |
| Control | `checklist`: one card, three steps, one "I've done all three" button |
| Treatment | `guided`: the same three steps, one card each, ending in "Claim 60 XP" |
| Split | 50/50 by Flagsmith Experimentation, identity `discord:<id>` |
| Members | 200 synthetic members, seed 11 |
| Exposure | `$flag_exposure` from `QuestExperiment.start`, the class the bot uses |
| Goal metric | `first_quest_completed`, sent once per member |
| Secondary | how far guided members got (steps done), from the CSV |

**The synthetic members.** Each is a Claude persona (`claude-haiku-5-5`) built from five
traits drawn with a fixed seed: Discord experience, why they joined, time available,
device and mood. A persona sees the exact embed text and button label the bot posts
(`guildgate.bot.quest_ui`) and chooses "do it" or "leave". The prompt never mentions an
experiment, a variant or an expected winner. No completion rate is coded in anywhere.

## Decision rule

- **Ship `guided`** (make it the flag's control value) if Flagsmith reports at least a
  **95% chance that guided beats checklist** on `first_quest_completed`.
- Otherwise, **keep `checklist`**.
- Before shipping to real members, repeat the test on real people in the `staging`
  experiment. A synthetic result decides what to test next, not what real users get.

## Limitations, stated up front

- These are language-model personas, not people. They may behave more consistently, or
  more rationally, than real members. The events are real Flagsmith events.
- The persona traits and their mix are our guesses at a community's make-up.
- A single model plays every member, so its quirks are shared by both arms equally.

## Reproduce

```bash
uv run python scripts/simulate_onboarding.py --members 200 --seed 11
uv run python -m guildgate.experiment_setup refresh --preset member --environment onboarding-sim
uv run python -m guildgate.experiment_setup status --preset member --environment onboarding-sim
```

## Results

Run on 27 November 2026, Flagsmith experiment 13 in `onboarding-sim`. All 200 members
finished (295 model calls, about 211,000 tokens, no failed calls). Flagsmith's
exposure and conversion counts match the script's CSV exactly.

| Variant | Members | Completed the quest | Rate |
|---|---:|---:|---:|
| Checklist (control) | 108 | 48 | 44.4% |
| Guided | 92 | 43 | 46.7% |

Flagsmith reports **+5.2% relative lift** for guided, a 95% interval from **−26.9% to
+37.2%**, and a **62.4% chance that guided wins**. The 108/92 split is within normal
variation for 200 members.

### Decision

62.4% is below the 95% bar, so **keep `checklist`**. Guided is not shown to be better.

### Why: where guided members stopped (secondary)

| Stopped at | Guided members |
|---|---:|
| Step 1 "Pick your roles" | 40 |
| Step 2 "Say hello" | 9 |
| Step 3 "Try the beta" | 0 |
| Finished | 43 |

40 of the 49 guided members who stopped did so at the first step. All 40 gave the roles
step as their reason, and 25 of them said they were on a phone. Step 1 asks the most
effort when it should ask the least. Once a member got past it, almost everyone
finished. So the problem is the order of the steps, not how they are presented.

Several of those 40 said they would skip the roles step and carry on. The guided card
has no Skip button, so in this simulation skipping meant leaving. That is a second
product finding, and a limitation of the result.

**Next test, from this result:** put "Say hello" first and "Pick your roles" last, and
add a Skip button to each guided step. Then repeat the test with real members in
`staging`.

Per-member data (persona, variant, steps done, last reason) is in
[experiment_onboarding_members.csv](experiment_onboarding_members.csv). The experiment
was completed after this result was read.
