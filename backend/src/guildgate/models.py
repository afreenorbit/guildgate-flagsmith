"""Domain models shared by the planner, the policy engine, the executor and the bot.

A ChangePlan is the only thing the LLM is allowed to produce. It never calls Flagsmith
directly: plans are validated, risk-scored, approved by a human (or by policy), and only
then executed by deterministic code.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ActionType(StrEnum):
    SET_ENABLED = "set_enabled"
    """Turn a flag on or off for everyone in an environment."""

    SET_VALUE = "set_value"
    """Change a flag's remote-config value in an environment."""

    SET_SEGMENT_OVERRIDE = "set_segment_override"
    """Turn a flag on/off (optionally to a percentage) for one segment."""

    REMOVE_SEGMENT_OVERRIDE = "remove_segment_override"
    """Delete a flag's override for one segment."""

    CREATE_SEGMENT = "create_segment"
    """Create a segment from trait conditions."""

    KILL_SWITCH = "kill_switch"
    """Emergency off: disables the flag and every segment override in the environment."""

    ARCHIVE_FEATURE = "archive_feature"
    """Archive a flag project-wide. Only Guildgate's stale-flag cleanup proposes it, never
    the planner. Flagsmith keeps serving an archived flag, so this is safe and reversible."""

    UNARCHIVE_FEATURE = "unarchive_feature"
    """Internal, rollback only: undo archive_feature."""

    RESTORE_FLAG = "restore_flag"
    """Internal, rollback only: put a flag back exactly as a receipt recorded it.
    `value` holds the recorded flag body as JSON. Never proposed by the planner."""


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class TraitCondition(BaseModel):
    trait: str = Field(description="Identity trait key, e.g. 'beta_tester'.")
    operator: str = Field(
        default="EQUAL",
        description="Flagsmith operator: EQUAL, NOT_EQUAL, CONTAINS, GREATER_THAN, ...",
    )
    value: str = Field(description="Value compared against the trait, as a string.")


class Action(BaseModel):
    type: ActionType
    feature: str | None = Field(default=None, description="Feature (flag) name.")
    environment: str | None = Field(default=None, description="Environment name.")
    enabled: bool | None = None
    value: str | None = Field(default=None, description="New remote-config value.")
    segment: str | None = Field(default=None, description="Segment name.")
    percentage: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="For segment overrides: share of the segment that gets the flag.",
    )
    conditions: list[TraitCondition] = Field(
        default_factory=list, description="For create_segment: all must match."
    )


class ChangePlan(BaseModel):
    """What the planner proposes. Nothing here has been applied yet."""

    summary: str = Field(description="One sentence a release captain can approve or reject.")
    rationale: str = Field(description="Why these actions satisfy the request.")
    actions: list[Action] = Field(default_factory=list)
    clarification_needed: str | None = Field(
        default=None,
        description="If the request is ambiguous, the question to ask instead of acting.",
    )


class PolicyDecision(BaseModel):
    risk: RiskLevel
    requires_approval: bool
    allowed: bool
    reasons: list[str] = Field(default_factory=list)


class ActionResult(BaseModel):
    action: Action
    ok: bool
    before: dict | None = None
    after: dict | None = None
    error: str | None = None


class Receipt(BaseModel):
    plan_id: str
    dry_run: bool
    results: list[ActionResult]

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)


class FlagState(BaseModel):
    """A compact, LLM-friendly view of one flag in one environment."""

    feature: str
    environment: str
    enabled: bool
    value: str | None = None
    segment_overrides: list[dict] = Field(default_factory=list)


class ProjectSnapshot(BaseModel):
    """Live state the grounded planner reads before proposing a plan."""

    environments: list[str]
    features: list[str]
    segments: list[dict]
    flags: list[FlagState]
