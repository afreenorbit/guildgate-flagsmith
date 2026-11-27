import pytest

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy
from guildgate.models import ActionType


@pytest.fixture
def approve_controls() -> AgentControls:
    return AgentControls(
        halted=False,
        autonomy=Autonomy.APPROVE,
        allowed_actions=frozenset(ActionType),
        planner_strategy=PlannerStrategy.LIVE_STATE,
    )
