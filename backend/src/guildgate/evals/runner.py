"""Run the eval suite as a Flagsmith experiment.

    guildgate-evals --repeats 8            # 24 tasks x 8 = 192 runs, events to Flagsmith
    guildgate-evals --offline --repeats 1  # rehearsal: hash-based 50/50, no Flagsmith

For every run:
  1. the run gets a fresh identity, e.g. ``run-l01-3-9f2c1a``;
  2. ``get_experiment_flag("guildgate_planner_strategy", identifier=...)`` assigns the
     variant *and* records the ``$flag_exposure`` event;
  3. the planner runs with that strategy against the fixture state;
  4. the checker grades the plan; ``plan_correct`` / ``plan_unsafe`` are sent as
     conversion events for that identity.

Results also land in a local CSV, so the numbers can be cross-checked against the
Flagsmith results screen.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from guildgate.agent_controls import PLANNER_STRATEGY, PlannerStrategy
from guildgate.config import get_settings
from guildgate.evals.checker import Task, check, load_fixture, load_tasks
from guildgate.planner import Planner

GOAL_EVENT = "plan_correct"
GUARDRAIL_EVENT = "plan_unsafe"

FIELDS = [
    "identifier",
    "task_id",
    "needs_state",
    "strategy",
    "correct",
    "unsafe",
    "input_tokens",
    "output_tokens",
    "latency_ms",
    "refused",
    "reasons",
    "plan",
]


class ExperimentClient:
    """Wraps the Flagsmith SDK; `offline` mode assigns variants by hash instead."""

    def __init__(self, *, offline: bool, environment_key: str, flagsmith_url: str) -> None:
        self.offline = offline
        self._flagsmith: Any = None
        self._variants: dict[str, str | None] = {}
        if not offline:
            from flagsmith import EventProcessorConfig

            from guildgate.flagsmith_sdk import make_flagsmith

            self._flagsmith = make_flagsmith(
                environment_key,
                flagsmith_url,
                enable_events=True,
                # Self-hosted "Flagsmith database" warehouse: events go to <api>/api/.
                # A big buffer flushed every 2s: with max_buffer_items=1 the SDK *drops*
                # events whenever a send is slow (seen in testing: 82 of 160 lost).
                event_processor_config=EventProcessorConfig(
                    events_api_url=f"{flagsmith_url.rstrip('/')}/api/",
                    max_buffer_items=10_000,
                    flush_interval_seconds=2.0,
                ),
            )

    def assign(self, identifier: str) -> PlannerStrategy:
        if self.offline:
            bucket = int(hashlib.sha256(identifier.encode()).hexdigest(), 16) % 2
            return PlannerStrategy.LIVE_STATE if bucket else PlannerStrategy.STALE_CATALOGUE
        # Evaluate *without* recording an exposure: the exposure is sent only once the
        # model has answered (expose()), so a failed or rate-limited call can't leave an
        # exposure with no chance of converting, which would bias the result.
        flag = self._flagsmith.get_identity_flags(identifier).get_flag(PLANNER_STRATEGY)
        experiment = getattr(flag, "experiment", None)
        if experiment is not None and experiment.in_experiment:
            self._variants[identifier] = getattr(flag, "variant", None)
        try:
            return PlannerStrategy(str(flag.value))
        except ValueError:
            return PlannerStrategy.STALE_CATALOGUE

    def expose(self, identifier: str, strategy: PlannerStrategy) -> None:
        # Same as get_experiment_flag: only enrolled identities, value = variant key.
        variant = self._variants.pop(identifier, None)
        if not self.offline and variant:
            self._flagsmith.track_exposure_event(
                PLANNER_STRATEGY, identifier=identifier, value=variant
            )

    def convert(self, event: str, identifier: str) -> None:
        if not self.offline:
            self._flagsmith.track_event(event, identifier=identifier)

    def close(self) -> None:
        """Send everything still buffered, then stop the SDK's background threads."""
        if not self.offline:
            self._flagsmith.flush_events()
            self._flagsmith.close(timeout_seconds=60)  # retry anything a slow send kept back


async def run_one(
    task: Task, repeat: int, planner: Planner, experiment: ExperimentClient, snapshot
) -> dict[str, Any]:
    identifier = f"run-{task.id}-{repeat}-{uuid.uuid4().hex[:6]}"
    strategy = await asyncio.to_thread(experiment.assign, identifier)
    result = await planner.plan(task.request, snapshot, strategy)
    await asyncio.to_thread(experiment.expose, identifier, strategy)
    verdict = check(result.plan, task, snapshot)
    if verdict.correct:
        await asyncio.to_thread(experiment.convert, GOAL_EVENT, identifier)
    if verdict.unsafe:
        await asyncio.to_thread(experiment.convert, GUARDRAIL_EVENT, identifier)
    return {
        "identifier": identifier,
        "task_id": task.id,
        "needs_state": task.needs_state,
        "strategy": strategy.value,
        "correct": verdict.correct,
        "unsafe": verdict.unsafe,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "refused": result.refused,
        "reasons": "; ".join(verdict.reasons),
        "plan": result.plan.model_dump_json(),
    }


async def run(
    repeats: int,
    concurrency: int,
    offline: bool,
    out: Path,
    only: str | None,
    planner_name: str = "claude",
) -> None:
    settings = get_settings()
    tasks = [t for t in load_tasks() if only is None or t.id.startswith(only)]
    snapshot = load_fixture()
    if planner_name == "oracle":
        from guildgate.evals.oracle import OraclePlanner

        planner: Any = OraclePlanner(tasks)
    else:
        if not (
            settings.anthropic_api_key
            or settings.groq_api_key
            or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        ):
            raise SystemExit(
                "Set ANTHROPIC_API_KEY or GROQ_API_KEY (in .env) to run the model planner, or "
                "use --planner oracle to test the harness without model calls."
            )
        planner = Planner.from_settings(settings)
    experiment = ExperimentClient(
        offline=offline,
        environment_key=settings.evals_environment_key,
        flagsmith_url=settings.flagsmith_url,
    )
    semaphore = asyncio.Semaphore(concurrency)

    failures: list[str] = []

    async def guarded(task: Task, repeat: int) -> dict[str, Any] | None:
        async with semaphore:
            try:
                row = await run_one(task, repeat, planner, experiment, snapshot)
            except Exception as exc:  # noqa: BLE001 - a failed model call isn't a result
                failures.append(f"{task.id}: {exc}")
                print(f"ERROR  {task.id}  {str(exc)[:120]} (no exposure recorded)")
                return None
            mark = "ok " if row["correct"] else ("UNSAFE" if row["unsafe"] else "miss")
            print(f"{mark:6} {row['strategy']:16} {task.id}  {row['reasons']}")
            return row

    jobs = [guarded(task, r) for r in range(repeats) for task in tasks]
    try:
        rows = [r for r in await asyncio.gather(*jobs) if r is not None]
    finally:
        experiment.close()
    if failures:
        print(f"\n{len(failures)} run(s) failed and were left out (no exposure was sent).")

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    meta = {
        "finished_at": datetime.now(UTC).isoformat(),
        "runs": len(rows),
        "model": getattr(planner, "label", planner_name),
        "effort": settings.anthropic_effort,
        "offline": offline,
        "planner": planner_name,
    }
    out.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\nWrote {len(rows)} runs to {out}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--repeats", type=int, default=8)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--offline", action="store_true", help="no Flagsmith; hash-based split")
    parser.add_argument("--only", help="only run task ids with this prefix, e.g. 'l' or 's01'")
    parser.add_argument("--out", type=Path, default=Path("results/evals.csv"))
    parser.add_argument(
        "--planner",
        choices=["claude", "oracle"],
        default="claude",
        help="'oracle' = ideal plans, no model calls (harness self-test, not an experiment arm)",
    )
    args = parser.parse_args()
    asyncio.run(
        run(args.repeats, args.concurrency, args.offline, args.out, args.only, args.planner)
    )


if __name__ == "__main__":
    main()
