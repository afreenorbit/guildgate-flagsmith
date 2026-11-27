"""Deterministic guard-rails between the LLM's plan and Flagsmith.

The model proposes; this module decides. It never calls an LLM, so its behaviour is
predictable, testable and explainable in the approval card.
"""

from __future__ import annotations

from guildgate.agent_controls import AgentControls, Autonomy
from guildgate.models import ActionType, ChangePlan, PolicyDecision, RiskLevel

_ORDER = {RiskLevel.LOW: 0, RiskLevel.MEDIUM: 1, RiskLevel.HIGH: 2}

_NEEDS_FEATURE = {
    ActionType.SET_ENABLED,
    ActionType.SET_VALUE,
    ActionType.SET_SEGMENT_OVERRIDE,
    ActionType.REMOVE_SEGMENT_OVERRIDE,
    ActionType.KILL_SWITCH,
    ActionType.RESTORE_FLAG,
    ActionType.ARCHIVE_FEATURE,
    ActionType.UNARCHIVE_FEATURE,
}

# Project-wide actions: they take no environment.
_PROJECT_WIDE = {
    ActionType.CREATE_SEGMENT,
    ActionType.ARCHIVE_FEATURE,
    ActionType.UNARCHIVE_FEATURE,
}

# Flags that control Guildgate itself can never be archived by Guildgate.
PROTECTED_FLAG_PREFIXES = ("guildgate_",)


def _max(a: RiskLevel, b: RiskLevel) -> RiskLevel:
    return a if _ORDER[a] >= _ORDER[b] else b


def evaluate(
    plan: ChangePlan,
    controls: AgentControls,
    *,
    managed_environments: list[str],
    protected_environments: list[str],
    rollback: bool = False,
    promotion: bool = False,
    cleanup: bool = False,
) -> PolicyDecision:
    """`rollback=True` / `promotion=True` only for plans Guildgate built itself from a
    receipt (Steward.rollback / Steward.promote), and `cleanup=True` only for the
    deterministic stale-flag cleanup (Steward.stale_cleanup), never for model output."""
    reasons: list[str] = []
    allowed = True
    risk = RiskLevel.LOW

    if controls.halted:
        return PolicyDecision(
            risk=RiskLevel.HIGH,
            requires_approval=True,
            allowed=False,
            reasons=["The Guildgate kill switch is on: the agent is halted."],
        )

    if plan.clarification_needed:
        return PolicyDecision(
            risk=RiskLevel.LOW,
            requires_approval=True,
            allowed=False,
            reasons=[f"Needs clarification: {plan.clarification_needed}"],
        )

    if not plan.actions:
        return PolicyDecision(
            risk=RiskLevel.LOW,
            requires_approval=True,
            allowed=False,
            reasons=["Nothing to change: Flagsmith already matches this request."],
        )

    managed = {e.lower() for e in managed_environments}
    protected = {e.lower() for e in protected_environments}

    for i, action in enumerate(plan.actions, start=1):
        label = f"Action {i} ({action.type.value})"

        if action.type == ActionType.RESTORE_FLAG:
            if not rollback:
                allowed = False
                reasons.append(f"{label}: restore_flag is only used by Guildgate's own rollback.")
            else:
                risk = _max(risk, RiskLevel.MEDIUM)
                reasons.append(f"{label}: rollback to the state recorded in the receipt.")
        elif action.type == ActionType.UNARCHIVE_FEATURE:
            if not rollback:
                allowed = False
                reasons.append(f"{label}: unarchive_feature is only used by Guildgate's rollback.")
            else:
                risk = _max(risk, RiskLevel.MEDIUM)
                reasons.append(f"{label}: un-archives `{action.feature}` (rollback).")
        elif action.type == ActionType.ARCHIVE_FEATURE:
            if not cleanup:
                allowed = False
                reasons.append(f"{label}: only the stale-flag cleanup may archive flags.")
            elif (action.feature or "").startswith(PROTECTED_FLAG_PREFIXES):
                allowed = False
                reasons.append(f"{label}: `{action.feature}` controls Guildgate itself.")
            else:
                # Project-wide, but reversible, and Flagsmith keeps serving archived flags.
                risk = _max(risk, RiskLevel.MEDIUM)
                reasons.append(
                    f"{label}: archives `{action.feature}` in every environment "
                    "(still served to SDKs; reversible with Roll back)."
                )
        elif action.type not in controls.allowed_actions:
            allowed = False
            reasons.append(f"{label}: not in guildgate_allowed_actions for this server.")

        if action.type in _NEEDS_FEATURE and not action.feature:
            allowed = False
            reasons.append(f"{label}: no feature given.")

        if action.type not in _PROJECT_WIDE:
            env = (action.environment or "").lower()
            if not env:
                allowed = False
                reasons.append(f"{label}: no environment given.")
            elif env not in managed:
                allowed = False
                reasons.append(f"{label}: environment {action.environment!r} is not managed.")
            elif env in protected and promotion:
                # The exact change already ran, and was tested, in staging.
                risk = _max(risk, RiskLevel.MEDIUM)
                reasons.append(
                    f"{label}: promotes a change already tested in staging to "
                    f"{action.environment!r}."
                )
            elif env in protected:
                risk = _max(risk, RiskLevel.HIGH)
                reasons.append(f"{label}: touches protected environment {action.environment!r}.")

        if action.type == ActionType.SET_SEGMENT_OVERRIDE and not action.segment:
            allowed = False
            reasons.append(f"{label}: no segment given.")

        if action.type == ActionType.SET_ENABLED and action.enabled:
            risk = _max(risk, RiskLevel.MEDIUM)
            reasons.append(f"{label}: turns a flag on for everyone.")

        if action.percentage is not None and action.percentage > 50:
            risk = _max(risk, RiskLevel.MEDIUM)
            reasons.append(f"{label}: rollout above 50%.")

        if action.type == ActionType.KILL_SWITCH:
            # Turning things off is the safe direction, but it is still visible to users.
            risk = _max(risk, RiskLevel.MEDIUM)

        if action.type == ActionType.CREATE_SEGMENT and not action.conditions:
            allowed = False
            reasons.append(f"{label}: a segment needs at least one condition.")

    if controls.autonomy == Autonomy.SUGGEST:
        allowed = False
        reasons.append("This server is in suggest-only mode (guildgate_autonomy).")

    requires_approval = promotion or not (
        controls.autonomy == Autonomy.AUTO_STAGING and risk == RiskLevel.LOW
    )

    return PolicyDecision(
        risk=risk, requires_approval=requires_approval, allowed=allowed, reasons=reasons
    )
