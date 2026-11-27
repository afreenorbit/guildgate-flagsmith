from dataclasses import replace

from guildgate.agent_controls import Autonomy
from guildgate.models import Action, ActionType, ChangePlan, RiskLevel
from guildgate.policy import evaluate

ENVS = dict(managed_environments=["staging", "production"], protected_environments=["production"])


def plan(*actions: Action) -> ChangePlan:
    return ChangePlan(summary="s", rationale="r", actions=list(actions))


def override(env: str = "staging", percentage: int | None = 20) -> Action:
    return Action(
        type=ActionType.SET_SEGMENT_OVERRIDE,
        feature="new_onboarding",
        environment=env,
        segment="Beta testers",
        percentage=percentage,
    )


def test_evaluate__small_staging_rollout__low_risk_needs_approval(approve_controls):
    # Given / When
    decision = evaluate(plan(override()), approve_controls, **ENVS)

    # Then
    assert decision.allowed
    assert decision.risk == RiskLevel.LOW
    assert decision.requires_approval


def test_evaluate__auto_staging_low_risk__runs_without_approval(approve_controls):
    # Given
    controls = replace(approve_controls, autonomy=Autonomy.AUTO_STAGING)

    # When
    decision = evaluate(plan(override()), controls, **ENVS)

    # Then
    assert decision.allowed
    assert not decision.requires_approval


def test_evaluate__production__high_risk_even_with_auto_staging(approve_controls):
    # Given
    controls = replace(approve_controls, autonomy=Autonomy.AUTO_STAGING)

    # When
    decision = evaluate(plan(override(env="production")), controls, **ENVS)

    # Then
    assert decision.risk == RiskLevel.HIGH
    assert decision.requires_approval


def test_evaluate__kill_switch_on__blocks_everything(approve_controls):
    # Given
    controls = replace(approve_controls, halted=True)

    # When
    decision = evaluate(plan(override()), controls, **ENVS)

    # Then
    assert not decision.allowed
    assert "kill switch" in decision.reasons[0]


def test_evaluate__action_not_allowed__blocked(approve_controls):
    # Given
    controls = replace(approve_controls, allowed_actions=frozenset({ActionType.KILL_SWITCH}))

    # When
    decision = evaluate(plan(override()), controls, **ENVS)

    # Then
    assert not decision.allowed
    assert any("guildgate_allowed_actions" in r for r in decision.reasons)


def test_evaluate__unmanaged_environment__blocked(approve_controls):
    # Given / When
    decision = evaluate(plan(override(env="qa")), approve_controls, **ENVS)

    # Then
    assert not decision.allowed


def test_evaluate__suggest_mode__never_executable(approve_controls):
    # Given
    controls = replace(approve_controls, autonomy=Autonomy.SUGGEST)

    # When
    decision = evaluate(plan(override()), controls, **ENVS)

    # Then
    assert not decision.allowed


def test_evaluate__large_rollout__medium_risk(approve_controls):
    # Given / When
    decision = evaluate(plan(override(percentage=80)), approve_controls, **ENVS)

    # Then
    assert decision.risk == RiskLevel.MEDIUM


def test_evaluate__clarification__not_executable(approve_controls):
    # Given
    p = ChangePlan(summary="s", rationale="r", clarification_needed="Which flag?")

    # When
    decision = evaluate(p, approve_controls, **ENVS)

    # Then
    assert not decision.allowed
