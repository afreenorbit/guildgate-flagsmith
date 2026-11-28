"""Set up, start and read the Track 01 experiment through the Flagsmith API.

    python -m guildgate.experiment_setup setup     # warehouse, variant key, metrics, experiment
    python -m guildgate.experiment_setup start     # start it (locks the flag)
    python -m guildgate.experiment_setup status    # exposures + results
    python -m guildgate.experiment_setup refresh   # ask Flagsmith to recompute (max every 5 min)

All steps are idempotent. They follow Flagsmith's own "set up with a coding agent"
recipe (docs/docs/experimentation/set-up-with-a-coding-agent.mdx):

* the environment needs a warehouse - self-hosted uses the "Flagsmith database" one;
* every multivariate variation needs a ``key`` or it records no exposures;
* ``control`` is the flag's own value (here ``stale_catalogue``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from typing import Any

from guildgate.agent_controls import PLANNER_STRATEGY, PlannerStrategy
from guildgate.config import get_settings
from guildgate.evals.runner import GOAL_EVENT, GUARDRAIL_EVENT
from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.quest import QUEST_FLAG, SUCCESS_EVENT, QuestVariant


@dataclass(frozen=True)
class ExperimentSpec:
    environment: str
    feature: str
    control_value: str
    variant_value: str  # also the variant key
    goal_event: str
    guardrail_event: str | None
    name: str
    hypothesis: str


AGENT = ExperimentSpec(
    environment="evals",
    feature=PLANNER_STRATEGY,
    control_value=PlannerStrategy.STALE_CATALOGUE.value,
    variant_value=PlannerStrategy.LIVE_STATE.value,
    goal_event=GOAL_EVENT,
    guardrail_event=GUARDRAIL_EVENT,
    name="Live state vs stale catalogue",
    hypothesis=(
        "Plans from live_state are correct at least 15 percentage points more often than plans "
        "from stale_catalogue, with no increase in unsafe plans."
    ),
)

MEMBER = ExperimentSpec(
    environment="staging",
    feature=QUEST_FLAG,
    control_value=QuestVariant.CHECKLIST.value,
    variant_value=QuestVariant.GUIDED.value,
    goal_event=SUCCESS_EVENT,
    guardrail_event=None,
    name="Guided first quest vs checklist",
    hypothesis=(
        "Members shown the guided, one-step-at-a-time first quest complete it more often "
        "than members shown the same three steps as a single checklist."
    ),
)

REPLICATION = ExperimentSpec(
    environment="evals",
    feature=PLANNER_STRATEGY,
    control_value=PlannerStrategy.STALE_CATALOGUE.value,
    variant_value=PlannerStrategy.LIVE_STATE.value,
    goal_event=GOAL_EVENT,
    guardrail_event=GUARDRAIL_EVENT,
    name="Replication on Claude: live state vs stale catalogue (run 2)",
    hypothesis=AGENT.hypothesis,
)

RERUN = ExperimentSpec(
    environment="evals",
    feature=PLANNER_STRATEGY,
    control_value=PlannerStrategy.STALE_CATALOGUE.value,
    variant_value=PlannerStrategy.LIVE_STATE.value,
    goal_event=GOAL_EVENT,
    guardrail_event=GUARDRAIL_EVENT,
    name="Fresh Claude rerun: live state vs stale catalogue",
    hypothesis=AGENT.hypothesis,
)

# Run 3, pre-registered in docs/EXPERIMENT_HYBRID.md before any call was made. Control is
# what is shipped (stale_catalogue, because run 2 was inconclusive); the treatment is the
# hybrid strategy suggested by run 2's exploratory state-dependent subgroup.
HYBRID = ExperimentSpec(
    environment="evals",
    feature=PLANNER_STRATEGY,
    control_value=PlannerStrategy.STALE_CATALOGUE.value,
    variant_value=PlannerStrategy.HYBRID.value,
    goal_event=GOAL_EVENT,
    guardrail_event=GUARDRAIL_EVENT,
    name="Run 3: hybrid (live state for relevant flags) vs names only",
    hypothesis=(
        "Giving the planner live state only for the flags a request is about makes plans "
        "correct more often than names only (Flagsmith chance to win >= 95%), with no "
        "unsafe plans and at most half the extra input tokens live_state needed (+23%)."
    ),
)

PRESETS = {
    "agent": AGENT,
    "replication": REPLICATION,
    "rerun": RERUN,
    "hybrid": HYBRID,
    "member": MEMBER,
}
EXPERIMENT_NAME = AGENT.name
HYPOTHESIS = AGENT.hypothesis


def _rows(data: Any) -> list[dict[str, Any]]:
    return data.get("results", []) if isinstance(data, dict) else list(data or [])


class ExperimentSetup:
    def __init__(
        self, admin: FlagsmithAdmin, environment: str | None = None, spec: ExperimentSpec = AGENT
    ) -> None:
        self.admin = admin
        self.spec = spec
        self.environment_name = environment or spec.environment

    async def _env_key(self) -> str:
        return (await self.admin.environment(self.environment_name)).api_key

    async def ensure_warehouse(self) -> dict[str, Any]:
        key = await self._env_key()
        path = f"/api/v1/environments/{key}/warehouse-connections/"
        existing = _rows(await self.admin._request("GET", path))
        if existing:
            return existing[0]
        return await self.admin._request(
            "POST",
            path,
            json={
                "name": "Flagsmith database",
                "warehouse_type": "postgres",
                "config": {"source": "flagsmith_database"},
            },
        )

    async def ensure_variant_key(self) -> dict[str, Any]:
        feature = await self.admin.feature(self.spec.feature)
        path = f"/api/v1/projects/{self.admin.project_id}/features/{feature.id}/mv-options/"
        options = _rows(await self.admin._request("GET", path))
        option = next(
            (o for o in options if o.get("string_value") == self.spec.variant_value), None
        )
        if option is None:
            # A new variant (e.g. hybrid): 0% outside experiments, so nothing changes for
            # real servers until the experiment (or a person) gives it traffic.
            return await self.admin._request(
                "POST",
                path,
                json={
                    "feature": feature.id,
                    "type": "unicode",
                    "string_value": self.spec.variant_value,
                    "key": self.spec.variant_value,
                    "default_percentage_allocation": 0,
                },
            )
        if option.get("key") != self.spec.variant_value:
            # PUT the whole option: a partial PATCH makes Flagsmith's serializer raise a
            # KeyError (HTTP 500) - see "Flagsmith bugs found" in docs/TESTING.md.
            option = await self.admin._request(
                "PUT",
                f"{path}{option['id']}/",
                json={
                    "feature": feature.id,
                    "type": option.get("type", "unicode"),
                    "string_value": option["string_value"],
                    "default_percentage_allocation": option["default_percentage_allocation"],
                    "key": self.spec.variant_value,
                },
            )
        return option

    async def _options(self, feature_id: int) -> list[dict[str, Any]]:
        path = f"/api/v1/projects/{self.admin.project_id}/features/{feature_id}/mv-options/"
        return _rows(await self.admin._request("GET", path))

    async def ensure_metric(self, name: str, direction: str) -> dict[str, Any]:
        key = await self._env_key()
        path = f"/api/v1/environments/{key}/experiment-metrics/"
        for metric in _rows(await self.admin._request("GET", path)):
            if metric["name"] == name:
                return metric
        return await self.admin._request(
            "POST",
            path,
            json={
                "name": name,
                "aggregation": "occurrence",
                "direction": direction,
                "definition": {"version": 1, "event": name},
            },
        )

    async def experiment(self) -> dict[str, Any] | None:
        key = await self._env_key()
        feature = await self.admin.feature(self.spec.feature)
        experiments = _rows(
            await self.admin._request("GET", f"/api/v1/environments/{key}/experiments/")
        )

        def feature_id(experiment: dict[str, Any]) -> int:
            # The list endpoint nests the feature; create/detail return its id.
            value = experiment["feature"]
            return value["id"] if isinstance(value, dict) else value

        return next(
            (e for e in experiments if feature_id(e) == feature.id and e["status"] != "completed"),
            None,
        )

    async def setup(self) -> dict[str, Any]:
        warehouse = await self.ensure_warehouse()
        option = await self.ensure_variant_key()
        goal = await self.ensure_metric(self.spec.goal_event, "up")
        metrics = [{"metric": goal["id"], "expected_direction": "increase"}]
        if self.spec.guardrail_event:
            guardrail = await self.ensure_metric(self.spec.guardrail_event, "down")
            metrics.append({"metric": guardrail["id"], "expected_direction": "not_increase"})
        existing = await self.experiment()
        if existing:
            return {"warehouse": warehouse["id"], "experiment": existing, "created": False}

        key = await self._env_key()
        feature = await self.admin.feature(self.spec.feature)
        experiment = await self.admin._request(
            "POST",
            f"/api/v1/environments/{key}/experiments/",
            json={
                "feature": feature.id,
                "name": self.spec.name,
                "hypothesis": self.spec.hypothesis,
                "metrics": metrics,
                "experiment_rollout": {
                    "enabled": True,
                    "rollout_percentage": 100,
                    "feature_state_value": {
                        "type": "string",
                        "value": self.spec.control_value,
                    },
                    # Flagsmith wants every variant listed: the treatment gets 50%, any
                    # other variant (e.g. live_state during the hybrid run) gets 0%.
                    "multivariate_feature_state_values": [
                        {
                            "multivariate_feature_option": o["id"],
                            "percentage_allocation": 50 if o["id"] == option["id"] else 0,
                        }
                        for o in await self._options(feature.id)
                    ],
                },
            },
        )
        return {"warehouse": warehouse["id"], "experiment": experiment, "created": True}

    async def _experiment_path(self) -> str:
        experiment = await self.experiment()
        if experiment is None:
            raise SystemExit(f"No open experiment on {self.spec.feature}; run `setup`.")
        return f"/api/v1/environments/{await self._env_key()}/experiments/{experiment['id']}/"

    async def start(self) -> dict[str, Any]:
        path = await self._experiment_path()
        current = await self.admin._request("GET", path)
        if current["status"] == "running":
            return current
        return await self.admin._request("POST", f"{path}start/")

    async def complete(self) -> dict[str, Any]:
        return await self.admin._request("POST", f"{await self._experiment_path()}complete/")

    async def refresh(self) -> None:
        path = await self._experiment_path()
        await self.admin._request("POST", f"{path}exposures/refresh/")
        await self.admin._request("POST", f"{path}results/refresh/")

    async def status(self) -> dict[str, Any]:
        path = await self._experiment_path()
        return {
            "experiment": await self.admin._request("GET", path),
            "exposures": await self.admin._request("GET", f"{path}exposures/"),
            "results": await self.admin._request("GET", f"{path}results/"),
        }


async def run(command: str, environment: str | None, preset: str = "agent") -> None:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    setup = ExperimentSetup(admin, environment, PRESETS[preset])
    try:
        result = await getattr(setup, command)()
        print(json.dumps(result, indent=2, default=str))
    finally:
        await admin.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("command", choices=["setup", "start", "status", "refresh", "complete"])
    parser.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default="agent",
        help="agent = planner strategy (evals env); member = Discord first-quest (staging)",
    )
    parser.add_argument("--environment", default=None, help="override the preset's environment")
    args = parser.parse_args()
    asyncio.run(run(args.command, args.environment, args.preset))


if __name__ == "__main__":
    main()
