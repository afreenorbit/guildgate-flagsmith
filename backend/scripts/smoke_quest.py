"""Prove the member experiment's event path end to end, without touching the real test.

Runs in a throwaway environment (``quest-smoke``): sets up the same experiment as
``experiment_setup --preset member``, then drives QuestExperiment - the exact class the
Discord bot uses - for 60 simulated members, including excluded team accounts, and
checks Flagsmith's exposure and conversion counts match. Deletes the environment after.

    docker compose --profile test run --rm tests python scripts/smoke_quest.py
"""

from __future__ import annotations

import asyncio
import json
import random
import tempfile
import time

from guildgate.bootstrap import enable_planner_strategy
from guildgate.config import get_settings
from guildgate.experiment_setup import MEMBER, ExperimentSetup
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError
from guildgate.quest import QUEST_FLAG, QuestExperiment, QuestProgress, QuestVariant

ENV = "quest-smoke"
MEMBERS = 60
TEAM = 5  # excluded accounts: must not appear in Flagsmith's counts


async def main() -> int:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        try:
            env = await admin.environment(ENV)
        except FlagsmithError:
            await admin._request(
                "POST", "/api/v1/environments/", json={"name": ENV, "project": admin.project_id}
            )
            admin._environments = None
            env = await admin.environment(ENV)
        await enable_planner_strategy(admin, [env.api_key], feature_name=QUEST_FLAG)
        setup = ExperimentSetup(admin, ENV, MEMBER)
        await setup.setup()
        print("status:", (await setup.start())["status"])

        progress = QuestProgress(tempfile.mktemp(suffix=".sqlite3"))
        quest = QuestExperiment(env.api_key, settings.flagsmith_url, progress)
        rng = random.Random(3)
        rates = {QuestVariant.CHECKLIST: 0.4, QuestVariant.GUIDED: 0.7}
        base = rng.randint(10**15, 10**16)
        for i in range(MEMBERS + TEAM):
            member = base + i
            reason = "excluded role: Release Captain" if i < TEAM else ""
            assignment = await quest.start(member, reason)
            if rng.random() < rates[assignment.variant]:
                await quest.complete(member, excluded=bool(reason))
                await quest.complete(member, excluded=bool(reason))  # double click: ignored
        quest.close()
        local = progress.summary()
        print("local (counted members only):", local)

        time.sleep(5)
        await setup.refresh()
        payload = None
        for _ in range(40):
            status = await setup.status()
            payload = ((status["results"] or {}).get("results") or {}).get("payload")
            if payload:
                break
            time.sleep(5)
        variants = payload["metrics"][0]["variants"] if payload else {}
        print("flagsmith:", json.dumps(variants))
        flagsmith = {
            ("checklist" if k == "control" else k): (v["n"], int(v["sum"]))
            for k, v in variants.items()
        }
        expected = {k: (v["exposed"], v["completed"]) for k, v in local.items() if v["exposed"]}
        ok = flagsmith == expected
        print("MATCH" if ok else f"MISMATCH expected {expected}")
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
