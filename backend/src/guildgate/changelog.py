"""Durable history of flag changes, fed by Flagsmith's signed environment webhooks.

Every change to a flag - from Guildgate, the dashboard, the API or the CLI - triggers a
FLAG_UPDATED webhook. Storing them answers "what changed in prod today?" and feeds the
console's audit page. (Flagsmith's own audit-log API can't be read with an organisation
API key; see docs/TESTING.md.)
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

_SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    environment TEXT NOT NULL,
    feature TEXT NOT NULL,
    scope TEXT NOT NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    changed_by TEXT NOT NULL
)
"""

ENV_ALIASES = {
    "prod": "production",
    "production": "production",
    "staging": "staging",
    "stage": "staging",
}


@dataclass(frozen=True)
class Change:
    at: str
    environment: str
    feature: str
    scope: str
    before: str
    after: str
    changed_by: str


class ChangeLog:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute(_SCHEMA)
        self._db.commit()

    def record(self, change: Change) -> None:
        self._db.execute(
            "INSERT INTO changes (at, environment, feature, scope, before, after, changed_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                change.at,
                change.environment,
                change.feature,
                change.scope,
                change.before,
                change.after,
                change.changed_by,
            ),
        )
        self._db.commit()

    def since(
        self, when: datetime, environment: str | None = None, limit: int = 50
    ) -> list[Change]:
        query = "SELECT * FROM changes WHERE at >= ?"
        args: list = [when.isoformat()]
        if environment:
            query += " AND lower(environment) = lower(?)"
            args.append(environment)
        query += " ORDER BY at DESC LIMIT ?"
        args.append(limit)
        return [
            Change(**{k: row[k] for k in Change.__dataclass_fields__})
            for row in self._db.execute(query, args).fetchall()
        ]


@dataclass(frozen=True)
class AuditQuery:
    environment: str | None
    since: datetime
    label: str


_AUDIT_INTENT = re.compile(
    r"\b(what|which|anything)\b.*\b(chang\w*|happen\w*|toggl\w*|flipp\w*)\b|\baudit\b|\bhistory\b",
    re.IGNORECASE,
)
_HOURS = re.compile(r"\b(?:last|past)\s+(\d{1,3})\s*(?:h|hours?)\b", re.IGNORECASE)
_DAYS = re.compile(r"\b(?:last|past)\s+(\d{1,2})\s*days?\b", re.IGNORECASE)


def parse_audit_query(text: str, now: datetime | None = None) -> AuditQuery | None:
    """Recognise 'what changed in prod today?'-style questions. None if it isn't one."""
    if not _AUDIT_INTENT.search(text):
        return None
    now = now or datetime.now(UTC)
    environment = next(
        (env for word, env in ENV_ALIASES.items() if re.search(rf"\b{word}\b", text, re.I)),
        None,
    )
    if match := _HOURS.search(text):
        hours = int(match[1])
        return AuditQuery(environment, now - timedelta(hours=hours), f"in the last {hours}h")
    if match := _DAYS.search(text):
        days = int(match[1])
        return AuditQuery(environment, now - timedelta(days=days), f"in the last {days} days")
    if re.search(r"\byesterday\b", text, re.I):
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        return AuditQuery(environment, start, "since yesterday")
    if re.search(r"\b(this week|week)\b", text, re.I):
        return AuditQuery(environment, now - timedelta(days=7), "in the last 7 days")
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return AuditQuery(environment, start, "today (UTC)")


def summarise(changes: list[Change], query: AuditQuery) -> str:
    where = query.environment or "any environment"
    if not changes:
        return f"No flag changes in {where} {query.label}."
    lines = [f"{len(changes)} flag change(s) in {where} {query.label}:"]
    for c in changes:
        at = c.at[11:16]
        scope = f" ({c.scope})" if c.scope else ""
        env = "" if query.environment else f"[{c.environment}] "
        lines.append(f"- {at} {env}`{c.feature}`{scope}: {c.before} -> {c.after} by {c.changed_by}")
    return "\n".join(lines)
