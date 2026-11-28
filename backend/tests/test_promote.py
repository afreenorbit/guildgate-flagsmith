"""Promote to production: a change applied and tested in staging, copied to production."""

from types import SimpleNamespace

import pytest

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.bot.client import PROMOTE, PROMOTE_COMMAND, receipt_buttons
from guildgate.bot.embeds import receipt_embed
from guildgate.executor import promotion_actions, same_flag
from guildgate.models import (
    Action,
    ActionResult,
    ActionType,
    ChangePlan,
    PolicyDecision,
    Receipt,
    RiskLevel,
)
from guildgate.policy import evaluate
from guildgate.steward import Steward, is_promotable

ENVS = dict(managed_environments=["staging", "production"], protected_environments=["production"])
OFF = {"environment_default": {"enabled": False, "value": None}, "segment_overrides": []}
ON_FOR_SUPPORTERS = {
    "environment_default": {"enabled": False, "value": None},
    "segment_overrides": [{"segment": {"id": 7}, "enabled": True, "priority": 0, "value": None}],
}
ROLLOUT = Action(
    type=ActionType.SET_SEGMENT_OVERRIDE,
    feature="dark_mode",
    environment="staging",
    segment="Supporters",
    percentage=40,
    enabled=True,
)


def controls(**kw) -> AgentControls:
    base = dict(
        halted=False,
        autonomy=Autonomy.AUTO_STAGING,
        allowed_actions=frozenset(ActionType) - {ActionType.RESTORE_FLAG},
        planner_strategy=PlannerStrategy.LIVE_STATE,
    )
    return AgentControls(**{**base, **kw})


def staging_receipt(plan_id: str = "p") -> Receipt:
    return Receipt(
        plan_id=plan_id,
        dry_run=False,
        results=[
            ActionResult(action=Action(type=ActionType.CREATE_SEGMENT, segment="X"), ok=True),
            ActionResult(action=ROLLOUT, ok=True, before=OFF, after=ON_FOR_SUPPORTERS),
        ],
    )


class FakeControls:
    def __init__(self, value: AgentControls) -> None:
        self.value = value

    async def for_guild(self, guild_id: int, *, fresh: bool = False) -> AgentControls:
        return self.value


@pytest.fixture
def steward(tmp_path) -> Steward:
    settings = SimpleNamespace(promote_from="staging", promote_to="production", **ENVS)
    s = Steward(
        settings,  # type: ignore[arg-type]
        admin=None,  # type: ignore[arg-type]
        planner=None,  # type: ignore[arg-type]
        controls=FakeControls(controls()),  # type: ignore[arg-type]
        store=ApprovalStore(str(tmp_path / "plans.db")),
    )
    s.staging_now = ON_FOR_SUPPORTERS  # type: ignore[attr-defined]

    async def current_flag(environment: str, feature: str) -> dict:
        return s.staging_now  # type: ignore[attr-defined]

    s.executor.current_flag = current_flag  # type: ignore[method-assign]
    return s


def applied_plan(store: ApprovalStore, request: str = "dark mode for 40% of supporters"):
    stored = store.create(
        guild_id=1,
        requester_id=10,
        request=request,
        plan=ChangePlan(
            summary="Dark mode for 40% of Supporters", rationale="r", actions=[ROLLOUT]
        ),
        decision=PolicyDecision(risk=RiskLevel.LOW, requires_approval=False, allowed=True),
    )
    store.decide(stored.id, PlanStatus.APPROVED, decided_by=0)
    store.record_receipt(stored.id, staging_receipt(stored.id))
    return store.get(stored.id)


# --- pure helpers ---------------------------------------------------------------------------


def test_promotion_actions__staging_receipt__retargets_flag_changes_only():
    # Given
    receipt = staging_receipt()
    receipt.results.append(
        ActionResult(
            action=Action(
                type=ActionType.SET_ENABLED, feature="f", environment="production", enabled=True
            ),
            ok=True,
        )
    )
    receipt.results.append(
        ActionResult(
            action=Action(type=ActionType.SET_VALUE, feature="g", environment="staging"),
            ok=False,
        )
    )

    # When
    actions = promotion_actions(receipt, "staging", "production")

    # Then: the segment isn't recreated, other envs and failures are ignored
    assert actions == [ROLLOUT.model_copy(update={"environment": "production"})]


def test_same_flag__override_order_and_priority__ignored():
    # Given
    a = {
        "environment_default": {"enabled": True, "value": None},
        "segment_overrides": [
            {"segment": {"id": 1}, "enabled": True, "priority": 0, "value": None},
            {"segment": {"id": 2}, "enabled": False, "priority": 1, "value": None},
        ],
    }
    b = {**a, "segment_overrides": [{**o, "priority": 9} for o in reversed(a["segment_overrides"])]}

    # When / Then
    assert same_flag(a, b)
    assert not same_flag(a, OFF)


def test_policy__promotion_to_production__medium_and_always_needs_approval():
    # Given
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[ROLLOUT.model_copy(update={"environment": "production"})],
    )

    # When
    promoted = evaluate(plan, controls(), promotion=True, **ENVS)
    direct = evaluate(plan, controls(), **ENVS)

    # Then
    assert promoted.allowed and promoted.requires_approval
    assert promoted.risk == RiskLevel.MEDIUM
    assert any("already tested in staging" in r for r in promoted.reasons)
    assert direct.risk == RiskLevel.HIGH


# --- Steward.promote ------------------------------------------------------------------------


async def test_promote__applied_staging_plan__pending_production_copy(steward):
    # Given
    original = applied_plan(steward.store)

    # When
    proposal = await steward.promote(original.id, guild_id=1, requester_id=20)

    # Then
    stored = proposal.stored
    assert stored.status == PlanStatus.PENDING
    assert stored.request == f"promote {original.id}"
    assert [a.environment for a in stored.plan.actions] == ["production"]
    assert stored.plan.actions[0].percentage == 40
    assert stored.decision.risk == RiskLevel.MEDIUM and stored.decision.requires_approval


async def test_promote__staging_changed_since__refused(steward):
    # Given: someone rolled staging back after the plan was applied
    original = applied_plan(steward.store)
    steward.staging_now = OFF

    # When / Then
    with pytest.raises(ValueError, match="has changed since"):
        await steward.promote(original.id, guild_id=1, requester_id=20)


async def test_promote__pending_or_rollback_plan__refused(steward):
    # Given
    pending = steward.store.create(
        guild_id=1,
        requester_id=10,
        request="x",
        plan=ChangePlan(summary="s", rationale="r", actions=[ROLLOUT]),
        decision=PolicyDecision(risk=RiskLevel.LOW, requires_approval=True, allowed=True),
    )
    rollback = applied_plan(steward.store, request="rollback abcdef12")

    # When / Then
    with pytest.raises(ValueError, match="hasn't been applied"):
        await steward.promote(pending.id, guild_id=1, requester_id=20)
    with pytest.raises(ValueError, match="Only changes someone asked for"):
        await steward.promote(rollback.id, guild_id=1, requester_id=20)
    with pytest.raises(KeyError):
        await steward.promote("nope0000", guild_id=1, requester_id=20)


async def test_promote__kill_switch_on__blocked(steward):
    # Given
    original = applied_plan(steward.store)
    steward.controls = FakeControls(controls(halted=True))

    # When
    proposal = await steward.promote(original.id, guild_id=1, requester_id=20)

    # Then
    assert proposal.stored.status == PlanStatus.BLOCKED


# --- Discord surface ------------------------------------------------------------------------


def test_is_promotable__applied_staging_plan__true_otherwise_false(steward):
    # Given
    original = applied_plan(steward.store)
    rollback = applied_plan(steward.store, request="rollback abcdef12")

    # When / Then
    assert is_promotable(original, "staging")
    assert not is_promotable(rollback, "staging")
    assert not is_promotable(original, "production")


@pytest.mark.parametrize(
    "text, plan_id",
    [
        ("promote 5e242a02", "5e242a02"),
        ("Promote plan 5e242a02 to production", "5e242a02"),
        ("ship 5e242a02 to prod", "5e242a02"),
    ],
)
def test_promote_command__variants__parsed(text, plan_id):
    # When
    match = PROMOTE_COMMAND.match(text)

    # Then
    assert match and match["id"] == plan_id


def test_receipt__staging_change__ready_to_test_with_promote_button(steward):
    # Given
    original = applied_plan(steward.store)

    # When
    embed = receipt_embed(original, original.receipt, ready_to_test_in="staging")
    view = receipt_buttons(original.id, promotable=True)

    # Then
    assert embed.title.startswith("Done in staging")
    assert any(f.name == "Ready to test" for f in embed.fields)
    ids = [item.custom_id for item in view.children]
    assert f"{PROMOTE}{original.id}" in ids
    assert len(embed) <= 6000


async def test_promote__already_waiting__refused(steward):
    # Given: a promotion of this plan is already pending
    original = applied_plan(steward.store)
    first = await steward.promote(original.id, guild_id=1, requester_id=20)

    # When / Then
    with pytest.raises(ValueError, match=f"{first.stored.id} is already waiting"):
        await steward.promote(original.id, guild_id=1, requester_id=20)
