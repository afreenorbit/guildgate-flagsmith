"""Applies an approved ChangePlan to Flagsmith, recording before/after for every action."""

from __future__ import annotations

import copy
import json
from typing import Any

from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError, all_of
from guildgate.models import Action, ActionResult, ActionType, ChangePlan, Receipt

PERCENTAGE_SPLIT = "PERCENTAGE_SPLIT"


def _value_payload(value: str | None) -> dict[str, str] | None:
    if value is None:
        return None
    lowered = value.strip().lower()
    if lowered in {"true", "false"}:
        return {"type": "boolean", "value": lowered}
    if lowered.lstrip("-").isdigit():
        return {"type": "integer", "value": lowered}
    return {"type": "string", "value": value}


def _variants(state: dict[str, Any]) -> dict[str, Any]:
    """Flagsmith rejects a `variants` key (even an empty one) on non-multivariate flags."""
    variants = [{"id": v["id"], "weight": v["weight"]} for v in state.get("variants") or []]
    return {"variants": variants} if variants else {}


def to_request_body(flag: dict[str, Any]) -> dict[str, Any]:
    """Convert a `__future__` flag response into a full PUT body."""
    default = flag.get("environment_default", {})
    body: dict[str, Any] = {
        "environment_default": {
            "enabled": bool(default.get("enabled")),
            "value": default.get("value"),
            **_variants(default),
        },
        "segment_overrides": [],
    }
    for override in flag.get("segment_overrides", []):
        body["segment_overrides"].append(
            {
                "segment": {"id": override["segment"]["id"]},
                "enabled": bool(override.get("enabled")),
                "priority": override.get("priority"),
                "value": override.get("value"),
                **_variants(override),
            }
        )
    return body


def apply_to_body(
    body: dict[str, Any], action: Action, segment_id: int | None = None
) -> dict[str, Any]:
    """Pure function: the flag body after `action`. Used for both dry runs and real runs."""
    after = copy.deepcopy(body)
    default = after["environment_default"]

    if action.type == ActionType.SET_ENABLED:
        default["enabled"] = bool(action.enabled)
    elif action.type == ActionType.SET_VALUE:
        default["value"] = _value_payload(action.value)
    elif action.type == ActionType.KILL_SWITCH:
        default["enabled"] = False
        for override in after["segment_overrides"]:
            override["enabled"] = False
    elif action.type == ActionType.SET_SEGMENT_OVERRIDE:
        assert segment_id is not None
        enabled = True if action.enabled is None else action.enabled
        existing = next(
            (o for o in after["segment_overrides"] if o["segment"]["id"] == segment_id), None
        )
        if existing:
            existing["enabled"] = enabled
            if action.value is not None:
                existing["value"] = _value_payload(action.value)
        else:
            after["segment_overrides"].append(
                {
                    "segment": {"id": segment_id},
                    "enabled": enabled,
                    "priority": len(after["segment_overrides"]),
                    "value": _value_payload(action.value),
                }
            )
    return after


def rollback_actions(receipt: Receipt) -> list[Action]:
    """Actions that put every flag a receipt touched back to its recorded *before* state.

    One restore per (feature, environment), using the earliest before-state, so a plan
    that changed the same flag twice is undone completely. Segments the plan created
    are left in place: they are harmless without an override, and deleting them could
    break other flags that started using them.
    """
    restores: dict[tuple[str, str], Action] = {}
    for result in receipt.results:
        action = result.action
        if result.ok and action.type == ActionType.ARCHIVE_FEATURE:
            restores.setdefault(
                (action.feature or "", "*archive*"),
                Action(type=ActionType.UNARCHIVE_FEATURE, feature=action.feature),
            )
            continue
        if action.type == ActionType.UNARCHIVE_FEATURE:
            continue
        if not result.ok or action.type == ActionType.CREATE_SEGMENT or result.before is None:
            continue
        key = (action.feature or "", action.environment or "")
        if key not in restores:
            restores[key] = Action(
                type=ActionType.RESTORE_FLAG,
                feature=action.feature,
                environment=action.environment,
                value=json.dumps(to_request_body(result.before)),
            )
    return list(restores.values())


_NOT_PROMOTED = {
    ActionType.CREATE_SEGMENT,
    ActionType.RESTORE_FLAG,
    ActionType.ARCHIVE_FEATURE,
    ActionType.UNARCHIVE_FEATURE,
}


def promotion_actions(receipt: Receipt, source: str, target: str) -> list[Action]:
    """The actions a receipt applied in `source`, re-targeted at `target`.

    Segments are project-wide in Flagsmith, so CREATE_SEGMENT is never repeated, and
    rollbacks (RESTORE_FLAG) are environment-specific snapshots, so they aren't promoted.
    """
    return [
        result.action.model_copy(update={"environment": target})
        for result in receipt.results
        if result.ok
        and result.action.type not in _NOT_PROMOTED
        and (result.action.environment or "").lower() == source.lower()
    ]


def same_flag(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Compare two flag bodies, ignoring override order and priorities."""

    def norm(body: dict[str, Any]) -> tuple[Any, ...]:
        body = to_request_body(body)
        default = body["environment_default"]
        overrides = sorted(
            (o["segment"]["id"], o["enabled"], json.dumps(o.get("value"), sort_keys=True))
            for o in body["segment_overrides"]
        )
        return default["enabled"], json.dumps(default.get("value"), sort_keys=True), overrides

    return norm(a) == norm(b)


class Executor:
    def __init__(self, admin: FlagsmithAdmin) -> None:
        self._admin = admin

    async def run(self, plan_id: str, plan: ChangePlan, *, dry_run: bool) -> Receipt:
        results: list[ActionResult] = []
        for action in plan.actions:
            try:
                results.append(await self._run_action(action, dry_run=dry_run))
            except FlagsmithError as exc:
                results.append(ActionResult(action=action, ok=False, error=str(exc)))
                break  # stop at the first failure so a plan never half-applies silently
        return Receipt(plan_id=plan_id, dry_run=dry_run, results=results)

    async def current_flag(self, environment: str, feature: str) -> dict[str, Any]:
        env = await self._admin.environment(environment)
        flag = await self._admin.feature(feature)
        return await self._admin.get_flag(env.api_key, flag.id)

    async def _run_action(self, action: Action, *, dry_run: bool) -> ActionResult:
        if action.type == ActionType.CREATE_SEGMENT:
            conditions = [
                {"operator": c.operator, "property": c.trait, "value": c.value}
                for c in action.conditions
            ]
            after = {"segment": action.segment, "conditions": conditions}
            if not dry_run:
                await self._admin.create_segment(action.segment or "unnamed", conditions)
            return ActionResult(action=action, ok=True, before=None, after=after)

        if action.type in (ActionType.ARCHIVE_FEATURE, ActionType.UNARCHIVE_FEATURE):
            feature = await self._admin.feature(action.feature or "")
            archive = action.type == ActionType.ARCHIVE_FEATURE
            before = {"feature": feature.name, "is_archived": not archive}
            after = {"feature": feature.name, "is_archived": archive}
            if not dry_run:
                row = await self._admin.set_archived(feature.id, archive)
                after = {"feature": feature.name, "is_archived": bool(row.get("is_archived"))}
            return ActionResult(action=action, ok=True, before=before, after=after)

        env = await self._admin.environment(action.environment or "staging")
        feature = await self._admin.feature(action.feature or "")

        if action.type == ActionType.REMOVE_SEGMENT_OVERRIDE:
            segment = await self._admin.segment(action.segment or "")
            before = await self._admin.get_flag(env.api_key, feature.id)
            after = (
                before
                if dry_run
                else await self._admin.remove_segment_override(env.api_key, feature.id, segment.id)
            )
            return ActionResult(action=action, ok=True, before=before, after=after)

        if action.type == ActionType.RESTORE_FLAG:
            before = to_request_body(await self._admin.get_flag(env.api_key, feature.id))
            after = to_request_body(json.loads(action.value or "{}"))
            if not dry_run:
                after = await self._admin.put_flag(env.api_key, feature.id, after)
            return ActionResult(action=action, ok=True, before=before, after=after)

        segment_id = None
        if action.type == ActionType.SET_SEGMENT_OVERRIDE:
            segment_id = await self._resolve_segment(action, dry_run=dry_run)

        current = await self._admin.get_flag(env.api_key, feature.id)
        before = to_request_body(current)
        after = apply_to_body(before, action, segment_id=segment_id)
        if not dry_run:
            # PUT replaces the whole flag in one call, so a plan never leaves a flag
            # half-updated between its default and its overrides.
            after = await self._admin.put_flag(env.api_key, feature.id, after)
        return ActionResult(action=action, ok=True, before=before, after=after)

    async def _resolve_segment(self, action: Action, *, dry_run: bool) -> int:
        """Return the segment to override, deriving a percentage slice when needed.

        Flagsmith expresses "20% of beta testers" as a segment whose rules are the base
        segment's rules plus a PERCENTAGE_SPLIT condition, so that is what we create.
        """
        base = await self._admin.segment(action.segment or "")
        if action.percentage is None or action.percentage >= 100:
            return base.id

        derived_name = f"{base.name} ({action.percentage}%)"
        try:
            return (await self._admin.segment(derived_name)).id
        except FlagsmithError:
            pass
        if dry_run:
            return -1
        split = all_of(
            [
                {"operator": PERCENTAGE_SPLIT, "property": None, "value": str(action.percentage)}
            ]  # null, not blank
        )
        derived = await self._admin.create_segment_from_rules(
            derived_name,
            [*base.rules, split],
            description=f"{action.percentage}% of {base.name}, created by Guildgate",
        )
        return derived.id
