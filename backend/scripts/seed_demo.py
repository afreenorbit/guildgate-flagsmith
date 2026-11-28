"""Seed a local Guildgate with realistic activity for screenshots and rehearsals.

Uses pre-written plans instead of a model (no API key needed), but everything else is
real: policy, the approval store, and changes applied to Flagsmith through the executor.
Run it inside the Guildgate container so it writes to the same database:

    docker compose exec -T guildgate python - < backend/scripts/seed_demo.py

Local development only. With a model key set, use the console or Discord instead.
"""

from __future__ import annotations

import asyncio
import sqlite3

from guildgate.agent_controls import AgentControlClient, Autonomy
from guildgate.approvals import ApprovalStore
from guildgate.config import get_settings
from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.models import Action, ActionType, ChangePlan
from guildgate.planner import PlanResult
from guildgate.steward import Steward

PLANS = {
    "roll out new_onboarding to 20% of beta testers in staging": ChangePlan(
        summary="Roll new_onboarding out to 20% of Beta testers in staging",
        rationale="Live state shows no rollout yet; a 20% slice of Beta testers is the smallest change.",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature="new_onboarding",
                environment="staging",
                segment="Beta testers",
                percentage=20,
            )
        ],
    ),
    "turn on dark_mode for Staff in staging": ChangePlan(
        summary="Turn dark_mode on for Staff in staging",
        rationale="A segment override for Staff leaves everyone else unchanged.",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature="dark_mode",
                environment="staging",
                segment="Staff",
                enabled=True,
            )
        ],
    ),
    "kill checkout_v2 in production": ChangePlan(
        summary="Kill checkout_v2 in production",
        rationale="Emergency request: turn the flag and every override off in production.",
        actions=[
            Action(type=ActionType.KILL_SWITCH, feature="checkout_v2", environment="production")
        ],
    ),
    "change the pricing banner in staging to say 'Cyber Monday: 40% off'": ChangePlan(
        summary="Set the staging pricing banner to 'Cyber Monday: 40% off'",
        rationale="Value-only change in staging.",
        actions=[
            Action(
                type=ActionType.SET_VALUE,
                feature="pricing_banner",
                environment="staging",
                value="Cyber Monday: 40% off",
            )
        ],
    ),
    "delete the whole production environment": ChangePlan(
        summary="I can't delete environments",
        rationale="Deleting an environment isn't an action Guildgate can take.",
        clarification_needed="Did you mean to turn specific production flags off?",
    ),
}


class SeedPlanner:
    label = "seeded (no model)"

    async def plan(self, request, snapshot, strategy) -> PlanResult:
        return PlanResult(
            plan=PLANS[request], strategy=strategy, input_tokens=0, output_tokens=0, latency_ms=0
        )


async def main() -> None:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=SeedPlanner(),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    guild = 1
    ids = {}
    for request in PLANS:
        proposal = await steward.propose(guild_id=guild, requester_id=1001, request=request)
        ids[request] = proposal.stored.id
        print(proposal.stored.id, proposal.stored.status, request)
    await steward.approve(
        ids["roll out new_onboarding to 20% of beta testers in staging"], 2002, guild
    )
    await steward.approve(ids["turn on dark_mode for Staff in staging"], 2002, guild)
    steward.reject(ids["change the pricing banner in staging to say 'Cyber Monday: 40% off'"], 2002)
    # "kill checkout_v2 in production" stays pending (high risk, needs a second person).
    await steward.set_guild_autonomy(4242, Autonomy.AUTO_STAGING)  # a second server
    await admin.aclose()
    print("seeded")


if __name__ == "__main__":
    db = sqlite3.connect(get_settings().database_path)
    db.execute("CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM changes WHERE feature LIKE 'live_%'")  # live-test noise
    db.commit()
    asyncio.run(main())
