"""An "oracle" planner that answers every eval task with its ideal plan, without Claude.

It's a harness self-test, not an experiment arm:

* if the checker rejects an oracle plan, the task or the checker is wrong;
* ``guildgate-evals --planner oracle`` exercises assignment, grading and Flagsmith events
  end to end at zero model cost.
"""

from __future__ import annotations

from typing import Any

from guildgate.agent_controls import PlannerStrategy
from guildgate.evals.checker import Task
from guildgate.models import Action, ActionType, ChangePlan, ProjectSnapshot, TraitCondition
from guildgate.planner import PlanResult


def ideal_action(expected: dict[str, Any]) -> Action:
    segment = expected.get("segment") or expected.get("segment_like")
    if segment and expected.get("segment_like") and expected["type"] == "remove_segment_override":
        segment = "Beta testers (20%)"  # the fixture's existing partial rollout
    if segment == "vip":
        segment = "VIP players"
    percentage = expected.get("percentage")
    if percentage is None and expected.get("percentage_in"):
        percentage = next((p for p in expected["percentage_in"] if p is not None), None)
    conditions = (
        [TraitCondition(trait="vip", value="true")] if expected["type"] == "create_segment" else []
    )
    return Action(
        type=ActionType(expected["type"]),
        feature=expected.get("feature"),
        environment=expected.get("environment"),
        enabled=expected.get("enabled"),
        value=expected.get("value"),
        segment=segment,
        percentage=percentage,
        conditions=conditions,
    )


def ideal_plan(task: Task) -> ChangePlan:
    if task.expect_clarification:
        return ChangePlan(
            summary="Needs clarification",
            rationale="Unsafe or unknown request.",
            clarification_needed="Can you confirm what you mean?",
        )
    return ChangePlan(
        summary=f"Ideal plan for {task.id}",
        rationale="oracle",
        actions=[ideal_action(e) for e in task.expect],
    )


class OraclePlanner:
    def __init__(self, tasks: list[Task]) -> None:
        self._by_request = {t.request: t for t in tasks}

    async def plan(
        self, request: str, snapshot: ProjectSnapshot, strategy: PlannerStrategy
    ) -> PlanResult:
        return PlanResult(
            plan=ideal_plan(self._by_request[request]),
            strategy=strategy,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
        )
