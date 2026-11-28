"""Prove the Flagsmith Experimentation pipeline works end to end, without Claude.

Runs in a *throwaway* environment (``evals-smoke``) so the real ``evals`` experiment
never sees synthetic data:

1. create ``evals-smoke`` and enable ``guildgate_planner_strategy`` there;
2. set up the warehouse, metrics and experiment (same code as the real one) and start it;
3. simulate N runs through the real ExperimentClient (get_experiment_flag records the
   exposure; plan_correct / plan_unsafe conversions are sent with fixed rates);
4. refresh, poll until Flagsmith has results, print them;
5. complete the experiment and delete ``evals-smoke``.

    docker compose --profile test run --rm tests python scripts/smoke_experiment.py
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid

from guildgate.agent_controls import PlannerStrategy
from guildgate.bootstrap import enable_planner_strategy
from guildgate.config import get_settings
from guildgate.evals.runner import GOAL_EVENT, GUARDRAIL_EVENT, ExperimentClient
from guildgate.experiment_setup import ExperimentSetup
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError

ENV = "evals-smoke"
RUNS = 160
RATES = {PlannerStrategy.STALE_CATALOGUE: 0.45, PlannerStrategy.LIVE_STATE: 0.80}


async def main() -> int:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        try:
            env = await admin.environment(ENV)
        except FlagsmithError:
            row = await admin._request(
                "POST", "/api/v1/environments/", json={"name": ENV, "project": admin.project_id}
            )
            env = await admin.environment(row["name"])
        await enable_planner_strategy(admin, [env.api_key])

        setup = ExperimentSetup(admin, ENV)
        created = await setup.setup()
        print(
            "experiment:",
            created["experiment"]["id"],
            "created" if created["created"] else "exists",
        )
        started = await setup.start()
        print("status:", started["status"])

        client = ExperimentClient(
            offline=False, environment_key=env.api_key, flagsmith_url=settings.flagsmith_url
        )
        rng = random.Random(7)
        counts = {s: [0, 0] for s in PlannerStrategy}
        for _ in range(RUNS):
            identifier = f"smoke-{uuid.uuid4().hex[:10]}"
            strategy = await asyncio.to_thread(client.assign, identifier)
            counts[strategy][0] += 1
            if rng.random() < RATES[strategy]:
                counts[strategy][1] += 1
                await asyncio.to_thread(client.convert, GOAL_EVENT, identifier)
            if rng.random() < 0.05:
                await asyncio.to_thread(client.convert, GUARDRAIL_EVENT, identifier)
        client.close()
        print("sent:", {k.value: {"runs": v[0], "correct": v[1]} for k, v in counts.items()})

        time.sleep(5)
        await setup.refresh()
        results = None
        for _ in range(40):
            status = await setup.status()
            results = (status["results"] or {}).get("results")
            if results and results.get("payload"):
                break
            time.sleep(5)
        print("exposures:", json.dumps(status["exposures"], default=str)[:600])
        print("results:", json.dumps(results, default=str)[:1500])
        ok = bool(results and results.get("payload"))
        await setup.complete()
        return 0 if ok else 1
    finally:
        try:
            env = await admin.environment(ENV)
            await admin._request("DELETE", f"/api/v1/environments/{env.api_key}/")
            print(f"deleted {ENV}")
        except FlagsmithError as exc:
            print(f"cleanup: {exc}")
        await admin.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
