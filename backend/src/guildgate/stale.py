"""Stale-flag cleanup: find flags nobody has touched in a while, and propose archiving them.

No model is involved. The finder reads every feature state Flagsmith holds for the managed
environments and only calls a flag stale when it is boring everywhere:

* nobody changed it (default, segment or identity overrides) for longer than the window,
* it has no segment or identity overrides left, so no rollout is in progress,
* it is in the same state (on or off, same value) in every managed environment,
* it is not multivariate (that is usually a live experiment),
* it is not one of Guildgate's own control flags.

The result is an ordinary ChangePlan of ``archive_feature`` actions, so it goes through the
same policy check, dry run, Release Captain approval, receipt and Roll back button as
everything else. Archiving is the safe first step: Flagsmith keeps serving an archived flag,
so nothing changes for users until the code that reads it is removed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.models import Action, ActionType, ChangePlan
from guildgate.policy import PROTECTED_FLAG_PREFIXES

DEFAULT_WINDOW = timedelta(days=30)

_INTENT = re.compile(
    r"\b(stale|unused|dead|clean ?up|cleanup)\b.*\bflags?\b"
    r"|\bflags?\b.*\b(stale|unused|dead)\b"
    r"|\bflags?\b.*\b(haven'?t|have not|not) (been )?(changed|touched|modified)",
    re.IGNORECASE,
)
_WINDOW = re.compile(r"(\d+)\s*(minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w)\b", re.I)
_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_stale_query(text: str) -> timedelta | None:
    """`which flags haven't changed in 30 days?` -> 30 days. None if it isn't that question."""
    if not _INTENT.search(text):
        return None
    match = _WINDOW.search(text)
    if not match:
        return DEFAULT_WINDOW
    amount, unit = int(match[1]), match[2].lower()
    return timedelta(**{_UNITS[unit[0]]: amount})


def humanise(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds >= 2 * 86400:
        return f"{seconds // 86400} days"
    if seconds >= 2 * 3600:
        return f"{seconds // 3600} hours"
    minutes = max(seconds // 60, 1)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def _parse_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


@dataclass(frozen=True)
class StaleFlag:
    feature: str
    idle: timedelta
    enabled: bool
    """True: fully rolled out (on everywhere). False: off everywhere (dead code)."""

    def line(self) -> str:
        if self.enabled:
            advice = "ON everywhere: fully rolled out, so its old code path can go"
        else:
            advice = "OFF everywhere: its new code path never shipped"
        return f"`{self.feature}`: unchanged for {humanise(self.idle)}; {advice}."


@dataclass
class StaleReport:
    window: timedelta
    environments: list[str]
    stale: list[StaleFlag] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)
    """(flag, why it is not stale), for transparency in the card."""

    def summary(self) -> str:
        return (
            f"{len(self.stale)} stale flag(s) not changed in {humanise(self.window)} "
            f"across {', '.join(self.environments)}; {len(self.kept)} kept."
        )


def classify(
    features: list[dict[str, Any]],
    states_by_env: dict[str, list[dict[str, Any]]],
    window: timedelta,
    now: datetime,
) -> StaleReport:
    """Pure: decide which flags are stale from raw Flagsmith rows."""
    report = StaleReport(window=window, environments=list(states_by_env))
    for row in sorted(features, key=lambda r: r["name"]):
        name = row["name"]
        if row.get("is_archived"):
            continue
        if name.startswith(PROTECTED_FLAG_PREFIXES):
            report.kept.append((name, "controls Guildgate itself"))
            continue
        if row.get("type") == "MULTIVARIATE":
            report.kept.append((name, "multivariate, probably an experiment"))
            continue

        last = _parse_time(row.get("created_date"))
        defaults: dict[str, tuple[bool, str]] = {}  # env -> (enabled, value)
        overrides: list[str] = []
        for env, states in states_by_env.items():
            for state in states:
                if state.get("feature") != row["id"]:
                    continue
                changed = _parse_time(state.get("updated_at"))
                if changed and (last is None or changed > last):
                    last = changed
                if state.get("identity") is not None:
                    overrides.append(f"identity overrides in {env}")
                elif state.get("feature_segment") is not None:
                    overrides.append(f"segment overrides in {env}")
                else:
                    value = json.dumps(state.get("feature_state_value"), sort_keys=True)
                    defaults[env] = (bool(state.get("enabled")), value)

        idle = now - last if last else timedelta(0)
        if idle < window:
            report.kept.append((name, f"changed {humanise(idle)} ago"))
        elif overrides:
            report.kept.append((name, f"still targeted ({sorted(set(overrides))[0]})"))
        elif len({on for on, _ in defaults.values()}) > 1:
            on = [e for e, (enabled, _) in defaults.items() if enabled]
            report.kept.append((name, f"rollout in progress (on only in {', '.join(on)})"))
        elif len(set(defaults.values())) > 1:
            report.kept.append((name, "value differs between environments"))
        else:
            report.stale.append(
                StaleFlag(feature=name, idle=idle, enabled=any(on for on, _ in defaults.values()))
            )
    return report


async def find_stale(
    admin: FlagsmithAdmin,
    environments: list[str],
    window: timedelta = DEFAULT_WINDOW,
    *,
    now: datetime | None = None,
) -> StaleReport:
    features = await admin.feature_rows()
    states_by_env: dict[str, list[dict[str, Any]]] = {}
    for name in environments:
        env = await admin.environment(name)
        states_by_env[env.name] = await admin.feature_states(env.id)
    return classify(features, states_by_env, window, now or datetime.now(UTC))


def cleanup_plan(report: StaleReport) -> ChangePlan:
    if not report.stale:
        kept = "; ".join(f"`{n}` ({why})" for n, why in report.kept[:8])
        return ChangePlan(
            summary=f"No stale flags: every flag changed within {humanise(report.window)} "
            "or is still in use.",
            rationale=f"Checked {', '.join(report.environments)}. Kept: {kept or 'none'}.",
        )
    lines = [f"- {flag.line()}" for flag in report.stale]
    kept = [f"- `{n}`: {why}" for n, why in report.kept[:8]]
    return ChangePlan(
        summary=f"Archive {len(report.stale)} stale flag(s) not changed in "
        f"{humanise(report.window)}",
        rationale="\n".join(
            [
                "Found by Guildgate's stale-flag check (no AI involved):",
                *lines,
                "Archiving hides a flag from the dashboard but Flagsmith keeps serving it, "
                "so users see no change. Remove the flag from code, then delete it.",
                *(["Kept:", *kept] if kept else []),
            ]
        )[:1000],
        actions=[
            Action(type=ActionType.ARCHIVE_FEATURE, feature=flag.feature) for flag in report.stale
        ],
    )
