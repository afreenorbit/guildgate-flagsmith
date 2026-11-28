from datetime import UTC, datetime

import pytest

from guildgate.bot.client import AUTONOMY_COMMAND
from guildgate.changelog import Change, ChangeLog, parse_audit_query, summarise

NOW = datetime(2026, 11, 27, 15, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "text, environment, label",
    [
        ("what changed in prod today?", "production", "today (UTC)"),
        ("What changed in production today", "production", "today (UTC)"),
        ("anything flipped in staging in the last 3 hours?", "staging", "in the last 3h"),
        ("which flags changed yesterday", None, "since yesterday"),
        ("show me the audit for the past 2 days", None, "in the last 2 days"),
        ("history", None, "today (UTC)"),
    ],
)
def test_parse_audit_query__questions__parsed(text, environment, label):
    # Given / When
    query = parse_audit_query(text, now=NOW)

    # Then
    assert query is not None
    assert (query.environment, query.label) == (environment, label)


@pytest.mark.parametrize(
    "text",
    ["roll out new_onboarding to 20% of beta testers", "kill checkout_v2 in production"],
)
def test_parse_audit_query__change_requests__not_audit(text):
    # Given / When / Then
    assert parse_audit_query(text, now=NOW) is None


def test_changelog__since_and_environment__filters(tmp_path):
    # Given
    log = ChangeLog(str(tmp_path / "c.sqlite3"))
    for env, at in [
        ("production", "2026-11-27T09:00:00+00:00"),
        ("staging", "2026-11-27T10:00:00+00:00"),
        ("production", "2026-11-26T12:00:00+00:00"),
    ]:
        log.record(
            Change(
                at=at,
                environment=env,
                feature="checkout_v2",
                scope="",
                before="ON",
                after="OFF",
                changed_by="guildgate",
            )
        )
    query = parse_audit_query("what changed in prod today?", now=NOW)

    # When
    found = log.since(query.since, query.environment)

    # Then
    assert len(found) == 1
    text = summarise(found, query)
    assert text.startswith("1 flag change(s) in production today (UTC):")
    assert "`checkout_v2`: ON -> OFF by guildgate" in text


def test_summarise__nothing__friendly():
    # Given / When / Then
    query = parse_audit_query("what changed in prod today", now=NOW)
    assert summarise([], query) == "No flag changes in production today (UTC)."


@pytest.mark.parametrize(
    "text, level",
    [
        ("autonomy auto_staging", "auto_staging"),
        ("set autonomy to suggest", "suggest"),
        ("Autonomy reset", "reset"),
    ],
)
def test_autonomy_command__variants__matched(text, level):
    # Given / When
    match = AUTONOMY_COMMAND.match(text)

    # Then
    assert match and match["level"].lower() == level


def test_autonomy_command__free_text__not_matched():
    assert AUTONOMY_COMMAND.match("what autonomy do we have?") is None
