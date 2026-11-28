"""The member experiment (Track 01): a first-quest card in Discord, A/B tested by Flagsmith.

A member clicks **Start my first quest** on the welcome post. Flagsmith assigns them a
variant of the multivariate flag ``quest_onboarding`` (stable per member, identity
``discord:<id>``) and records the exposure; finishing the quest sends the conversion
event ``first_quest_completed``.

* ``checklist`` (control) - one card listing three things to do, and a "done" button.
* ``guided`` (treatment) - the same three things, one step at a time, ending in "Claim XP".

Bots and members holding an excluded role (by default ``Release Captain`` - the team
running the test) see the card but send no events, so the result only counts real
members. Each member counts once: progress is kept in SQLite.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

QUEST_FLAG = "quest_onboarding"
SUCCESS_EVENT = "first_quest_completed"

STEPS = [
    (
        "Pick your roles",
        "Head to **#roles** (or ask a Release Captain) and grab the roles you want.",
    ),
    ("Say hello", "Post one line about yourself in **#general**."),
    ("Try the beta", "Open the Questboard demo and look for features your roles unlock."),
]


class QuestVariant(StrEnum):
    CHECKLIST = "checklist"
    GUIDED = "guided"


@dataclass(frozen=True)
class Assignment:
    variant: QuestVariant
    excluded: bool
    reason: str = ""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS quest_progress (
    member_id INTEGER PRIMARY KEY,
    variant TEXT NOT NULL,
    excluded INTEGER NOT NULL,
    exposed_at TEXT NOT NULL,
    completed_at TEXT
)
"""


class QuestProgress:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute(_SCHEMA)
        self._db.commit()

    def exposed(self, member_id: int, assignment: Assignment) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO quest_progress (member_id, variant, excluded, exposed_at) "
            "VALUES (?, ?, ?, ?)",
            (
                member_id,
                assignment.variant.value,
                int(assignment.excluded),
                datetime.now(UTC).isoformat(),
            ),
        )
        self._db.commit()

    def complete(self, member_id: int) -> bool:
        """Mark complete. True only the first time, so each member converts once."""
        cursor = self._db.execute(
            "UPDATE quest_progress SET completed_at = ? WHERE member_id = ? AND completed_at IS NULL",
            (datetime.now(UTC).isoformat(), member_id),
        )
        self._db.commit()
        return cursor.rowcount == 1

    def summary(self) -> dict[str, dict[str, int]]:
        """Counts per variant, counted members only (excluded accounts are left out)."""
        out: dict[str, dict[str, int]] = {
            v.value: {"exposed": 0, "completed": 0} for v in QuestVariant
        }
        rows = self._db.execute(
            "SELECT variant, COUNT(*) AS n, COUNT(completed_at) AS c FROM quest_progress "
            "WHERE excluded = 0 GROUP BY variant"
        ).fetchall()
        for row in rows:
            out[row["variant"]] = {"exposed": row["n"], "completed": row["c"]}
        return out


def is_excluded(role_names: set[str], is_bot: bool, excluded_roles: list[str]) -> str:
    """Why this member is excluded from the reported result, or '' if they count."""
    if is_bot:
        return "bot account"
    hit = sorted(role_names & set(excluded_roles))
    return f"excluded role: {', '.join(hit)}" if hit else ""


def parse_variant(value: Any) -> QuestVariant:
    try:
        return QuestVariant(str(value))
    except ValueError:
        return QuestVariant.CHECKLIST


class QuestExperiment:
    """Assigns variants and sends exposure/conversion events through the Flagsmith SDK."""

    def __init__(self, environment_key: str, api_url: str, progress: QuestProgress) -> None:
        from flagsmith import EventProcessorConfig

        from guildgate.flagsmith_sdk import make_flagsmith

        self.progress = progress
        self._flagsmith = make_flagsmith(
            environment_key,
            api_url,
            enable_events=True,
            event_processor_config=EventProcessorConfig(
                events_api_url=f"{api_url.rstrip('/')}/api/",
                max_buffer_items=10_000,
                flush_interval_seconds=2.0,
            ),
        )

    @staticmethod
    def identity(member_id: int) -> str:
        return f"discord:{member_id}"

    def _assign(self, member_id: int, excluded_reason: str) -> Assignment:
        identifier = self.identity(member_id)
        if excluded_reason:
            # Evaluate without recording an exposure.
            flag = self._flagsmith.get_identity_flags(identifier).get_flag(QUEST_FLAG)
            return Assignment(parse_variant(flag.value), True, excluded_reason)
        flag = self._flagsmith.get_experiment_flag(QUEST_FLAG, identifier=identifier)
        return Assignment(parse_variant(flag.value), False)

    async def start(self, member_id: int, excluded_reason: str) -> Assignment:
        assignment = await asyncio.to_thread(self._assign, member_id, excluded_reason)
        self.progress.exposed(member_id, assignment)
        return assignment

    async def complete(self, member_id: int, excluded: bool) -> bool:
        """Record the conversion once per member. Returns True if this was the first time."""
        first = self.progress.complete(member_id)
        if first and not excluded:
            await asyncio.to_thread(
                self._flagsmith.track_event, SUCCESS_EVENT, identifier=self.identity(member_id)
            )
        return first

    def close(self) -> None:
        self._flagsmith.flush_events()
        self._flagsmith.close(timeout_seconds=30)
