"""Flagsmith on Guildgate: the agent's own behaviour is controlled by feature flags.

Every Discord server (guild) is a Flagsmith identity in the *control* environment, so an
operator can, from Flagsmith:

* flip ``guildgate_kill_switch`` to stop the agent everywhere (or for one server),
* move a server between autonomy levels with ``guildgate_autonomy``,
* restrict which action types the agent may take with ``guildgate_allowed_actions``,
* choose the planner strategy with ``guildgate_planner_strategy`` - the multivariate flag
  whose variants are compared in the Track 01 experiment,
* require a community vote before any plan is approved with ``guildgate_community_review``
  (its value sets the quorum and the share of "looks good" votes needed).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from guildgate.models import ActionType
from guildgate.review import REVIEW_FLAG, ReviewPolicy

KILL_SWITCH = "guildgate_kill_switch"
AUTONOMY = "guildgate_autonomy"
ALLOWED_ACTIONS = "guildgate_allowed_actions"
PLANNER_STRATEGY = "guildgate_planner_strategy"


class Autonomy(StrEnum):
    SUGGEST = "suggest"
    """Plans are shown but can never be executed from Discord."""

    APPROVE = "approve"
    """Every plan needs a human click before it runs. The default."""

    AUTO_STAGING = "auto_staging"
    """Low-risk plans that touch no protected environment run straight away."""


class PlannerStrategy(StrEnum):
    STALE_CATALOGUE = "stale_catalogue"
    """Control: the planner only knows the names of flags, segments and environments."""

    LIVE_STATE = "live_state"
    """Treatment: the planner reads the live state of every flag before planning."""

    HYBRID = "hybrid"
    """Follow-up treatment: names of everything, plus live state only for the flags the
    request is about (see planner.relevant_flags). Pre-registered in
    docs/EXPERIMENT_HYBRID.md after run 2's exploratory subgroup result."""


@dataclass(frozen=True)
class AgentControls:
    halted: bool
    autonomy: Autonomy
    allowed_actions: frozenset[ActionType]
    planner_strategy: PlannerStrategy
    review: ReviewPolicy | None = None
    """Set when guildgate_community_review is on: plans need a community vote first."""

    @classmethod
    def safe_defaults(cls) -> AgentControls:
        """Used when Flagsmith cannot be reached: the agent may only make suggestions."""
        return cls(
            halted=False,
            autonomy=Autonomy.SUGGEST,
            allowed_actions=frozenset(),
            planner_strategy=PlannerStrategy.LIVE_STATE,
        )


class FlagsLike(Protocol):
    def is_feature_enabled(self, feature_name: str) -> bool: ...
    def get_feature_value(self, feature_name: str) -> Any: ...


def parse_controls(flags: FlagsLike) -> AgentControls:
    autonomy_raw = str(flags.get_feature_value(AUTONOMY) or Autonomy.APPROVE)
    try:
        autonomy = Autonomy(autonomy_raw)
    except ValueError:
        autonomy = Autonomy.SUGGEST

    actions_raw = str(flags.get_feature_value(ALLOWED_ACTIONS) or "")
    allowed: set[ActionType] = set()
    for name in (part.strip() for part in actions_raw.split(",")):
        if name in ActionType._value2member_map_:
            allowed.add(ActionType(name))

    strategy_raw = str(flags.get_feature_value(PLANNER_STRATEGY) or PlannerStrategy.LIVE_STATE)
    try:
        strategy = PlannerStrategy(strategy_raw)
    except ValueError:
        strategy = PlannerStrategy.LIVE_STATE

    return AgentControls(
        halted=flags.is_feature_enabled(KILL_SWITCH),
        autonomy=autonomy,
        allowed_actions=frozenset(allowed),
        planner_strategy=strategy,
        review=_review_policy(flags),
    )


def _review_policy(flags: FlagsLike) -> ReviewPolicy | None:
    # Older installs have no review flag yet; that just means review is off.
    try:
        if not flags.is_feature_enabled(REVIEW_FLAG):
            return None
        return ReviewPolicy.parse(flags.get_feature_value(REVIEW_FLAG))
    except Exception:  # noqa: BLE001 - FlagsmithFeatureDoesNotExistError and friends
        return None


class AgentControlClient:
    """Reads AgentControls for a guild from the Flagsmith control environment."""

    # Controls are read on every request; a few seconds of caching avoids repeated round
    # trips per page while keeping a kill switch flipped in Flagsmith effective within
    # CACHE_SECONDS. Guildgate's own kill-switch endpoint clears the cache at once.
    CACHE_SECONDS = 3.0

    def __init__(self, environment_key: str, api_url: str) -> None:
        from guildgate.flagsmith_sdk import make_flagsmith

        self._flagsmith = make_flagsmith(environment_key, api_url)
        self._cache: dict[int, tuple[float, AgentControls]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    def _read(self, guild_id: int) -> AgentControls:
        flags = self._flagsmith.get_identity_flags(
            f"guild:{guild_id}", traits={"guild_id": str(guild_id)}
        )
        return parse_controls(flags)

    async def for_guild(self, guild_id: int, *, fresh: bool = False) -> AgentControls:
        cached = self._cache.get(guild_id)
        if cached and not fresh and time.monotonic() - cached[0] < self.CACHE_SECONDS:
            return cached[1]
        try:
            controls = await asyncio.to_thread(self._read, guild_id)
        except Exception:  # noqa: BLE001 - fail closed, never fail open
            return AgentControls.safe_defaults()
        self._cache[guild_id] = (time.monotonic(), controls)
        return controls
