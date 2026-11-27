"""Durable store of proposed plans and their approval decisions (SQLite, stdlib only).

This is Guildgate's open-source approval gate: open-source Flagsmith has no change
requests, so every plan the agent proposes is recorded here with who asked, who approved
or rejected it, and the receipt of what actually changed.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from guildgate.models import ChangePlan, PolicyDecision, Receipt
from guildgate.review import CastVote, Vote, clean_comment


class PlanStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    FAILED = "failed"
    BLOCKED = "blocked"
    SUPERSEDED = "superseded"
    """The community asked for changes and a captain had the AI revise it."""


@dataclass
class StoredPlan:
    id: str
    guild_id: int
    requester_id: int
    request: str
    plan: ChangePlan
    decision: PolicyDecision
    status: PlanStatus
    decided_by: int | None
    receipt: Receipt | None
    created_at: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    requester_id INTEGER NOT NULL,
    request TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    status TEXT NOT NULL,
    decided_by INTEGER,
    receipt_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# One row per member per plan: voting again replaces the earlier vote.
_VOTES = """
CREATE TABLE IF NOT EXISTS votes (
    plan_id TEXT NOT NULL,
    voter_id INTEGER NOT NULL,
    vote TEXT NOT NULL,
    comment TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (plan_id, voter_id)
)
"""


class ApprovalStore:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute(_SCHEMA)
        self._db.execute(_VOTES)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS plan_cards (plan_id TEXT PRIMARY KEY, "
            "channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL)"
        )
        self._db.commit()

    def create(
        self,
        *,
        guild_id: int,
        requester_id: int,
        request: str,
        plan: ChangePlan,
        decision: PolicyDecision,
    ) -> StoredPlan:
        plan_id = uuid.uuid4().hex[:8]
        now = datetime.now(UTC).isoformat()
        status = PlanStatus.PENDING if decision.allowed else PlanStatus.BLOCKED
        self._db.execute(
            "INSERT INTO plans VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
            (
                plan_id,
                guild_id,
                requester_id,
                request,
                plan.model_dump_json(),
                decision.model_dump_json(),
                status.value,
                now,
                now,
            ),
        )
        self._db.commit()
        stored = self.get(plan_id)
        assert stored is not None
        return stored

    def get(self, plan_id: str) -> StoredPlan | None:
        row = self._db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if row is None:
            return None
        return StoredPlan(
            id=row["id"],
            guild_id=row["guild_id"],
            requester_id=row["requester_id"],
            request=row["request"],
            plan=ChangePlan.model_validate_json(row["plan_json"]),
            decision=PolicyDecision.model_validate_json(row["decision_json"]),
            status=PlanStatus(row["status"]),
            decided_by=row["decided_by"],
            receipt=Receipt.model_validate_json(row["receipt_json"])
            if row["receipt_json"]
            else None,
            created_at=row["created_at"],
        )

    def decide(self, plan_id: str, status: PlanStatus, decided_by: int) -> bool:
        """Move a pending plan to approved/rejected. Returns False if it was not pending."""
        cursor = self._db.execute(
            "UPDATE plans SET status = ?, decided_by = ?, updated_at = ? "
            "WHERE id = ? AND status = ?",
            (status.value, decided_by, datetime.now(UTC).isoformat(), plan_id, "pending"),
        )
        self._db.commit()
        return cursor.rowcount == 1

    def supersede(self, plan_id: str, decided_by: int) -> bool:
        """Retire a pending plan in favour of a revision. False if it was not pending."""
        return self.decide(plan_id, PlanStatus.SUPERSEDED, decided_by)

    def cast_vote(self, plan_id: str, voter_id: int, vote: Vote, comment: str | None) -> None:
        self._db.execute(
            "INSERT INTO votes VALUES (?, ?, ?, ?, ?) ON CONFLICT (plan_id, voter_id) "
            "DO UPDATE SET vote = excluded.vote, comment = excluded.comment, "
            "updated_at = excluded.updated_at",
            (
                plan_id,
                voter_id,
                Vote(vote).value,
                clean_comment(comment) if vote == Vote.CHANGE_REQUIRED else None,
                datetime.now(UTC).isoformat(),
            ),
        )
        self._db.commit()

    def votes(self, plan_id: str) -> list[CastVote]:
        rows = self._db.execute(
            "SELECT voter_id, vote, comment FROM votes WHERE plan_id = ? ORDER BY updated_at",
            (plan_id,),
        ).fetchall()
        return [CastVote(r["voter_id"], Vote(r["vote"]), r["comment"]) for r in rows]

    def remember_card(self, plan_id: str, channel_id: int, message_id: int) -> None:
        """Where the plan's Discord card is, so votes from elsewhere can refresh it."""
        self._db.execute(
            "INSERT OR REPLACE INTO plan_cards VALUES (?, ?, ?)", (plan_id, channel_id, message_id)
        )
        self._db.commit()

    def card(self, plan_id: str) -> tuple[int, int] | None:
        row = self._db.execute(
            "SELECT channel_id, message_id FROM plan_cards WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        return (row["channel_id"], row["message_id"]) if row else None

    def record_receipt(self, plan_id: str, receipt: Receipt) -> None:
        status = PlanStatus.APPLIED if receipt.ok else PlanStatus.FAILED
        self._db.execute(
            "UPDATE plans SET status = ?, receipt_json = ?, updated_at = ? WHERE id = ?",
            (status.value, receipt.model_dump_json(), datetime.now(UTC).isoformat(), plan_id),
        )
        self._db.commit()

    def recent(self, guild_id: int, limit: int = 10) -> list[dict]:
        rows = self._db.execute(
            "SELECT id, request, status, created_at FROM plans WHERE guild_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def list(self, limit: int = 50) -> list[StoredPlan]:
        rows = self._db.execute(
            "SELECT id FROM plans ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [p for p in (self.get(r["id"]) for r in rows) if p is not None]

    def export(self) -> str:
        rows = self._db.execute("SELECT * FROM plans ORDER BY created_at").fetchall()
        return json.dumps([dict(r) for r in rows], indent=2)
