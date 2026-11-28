"""Summarise an evals CSV per variant, as a cross-check of Flagsmith's results screen.

Uses the same idea as Flagsmith's engine (a Bayesian chance-to-win), via Monte Carlo
draws from Beta(1 + successes, 1 + failures) posteriors. Flagsmith remains the source of
truth for the submission; this is for sanity checks and the README table.
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import mean


def load(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def chance_to_win(a: tuple[int, int], b: tuple[int, int], draws: int = 20000) -> float:
    """P(rate_b > rate_a) for (successes, trials) pairs."""
    rng = random.Random(42)
    wins = 0
    for _ in range(draws):
        pa = rng.betavariate(1 + a[0], 1 + a[1] - a[0])
        pb = rng.betavariate(1 + b[0], 1 + b[1] - b[0])
        wins += pb > pa
    return wins / draws


def summarise(rows: list[dict[str, str]]) -> str:
    by_strategy: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_strategy[row["strategy"]].append(row)

    lines = [
        "| Variant | Runs | Correct | Unsafe | Correct (state-dependent tasks) | Avg input tokens | Avg latency |",
        "|---|---|---|---|---|---|---|",
    ]
    counts: dict[str, tuple[int, int]] = {}
    for strategy, group in sorted(by_strategy.items()):
        n = len(group)
        correct = sum(r["correct"] == "True" for r in group)
        unsafe = sum(r["unsafe"] == "True" for r in group)
        stateful = [r for r in group if r["needs_state"] == "True"]
        stateful_ok = sum(r["correct"] == "True" for r in stateful)
        counts[strategy] = (correct, n)
        lines.append(
            f"| {strategy} | {n} | {correct / n:.0%} | {unsafe / n:.0%} | "
            f"{(stateful_ok / len(stateful)) if stateful else 0:.0%} | "
            f"{mean(int(r['input_tokens']) for r in group):,.0f} | "
            f"{mean(int(r['latency_ms']) for r in group) / 1000:.1f}s |"
        )

    for variant in ("live_state", "hybrid"):
        if {"stale_catalogue", variant} <= counts.keys():
            p = chance_to_win(counts["stale_catalogue"], counts[variant])
            lines.append(f"\nChance that {variant} beats stale_catalogue on plan_correct: {p:.1%}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path, nargs="?", default=Path("results/evals.csv"))
    args = parser.parse_args()
    print(summarise(load(args.csv)))


if __name__ == "__main__":
    main()
