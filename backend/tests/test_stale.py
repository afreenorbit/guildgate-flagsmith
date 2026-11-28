from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.bot.embeds import describe
from guildgate.executor import Executor, rollback_actions
from guildgate.flagsmith_admin import Environment, Feature
from guildgate.models import Action, ActionResult, ActionType, ChangePlan, Receipt, RiskLevel
from guildgate.policy import evaluate
from guildgate.stale import DEFAULT_WINDOW, classify, cleanup_plan, humanise, parse_stale_query
from guildgate.steward import Steward

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
OLD = (NOW - timedelta(days=45)).isoformat()
RECENT = (NOW - timedelta(hours=3)).isoformat()
ENVS = {"managed_environments": ["staging", "production"], "protected_environments": ["production"]}


def feature(fid: int, name: str, **kw) -> dict:
    return {
        "id": fid,
        "name": name,
        "type": "STANDARD",
        "is_archived": False,
        "created_date": OLD,
        **kw,
    }


def state(fid: int, enabled: bool, updated: str = OLD, **kw) -> dict:
    return {
        "feature": fid,
        "enabled": enabled,
        "updated_at": updated,
        "identity": None,
        "feature_segment": None,
        **kw,
    }


def controls(**kw) -> AgentControls:
    base = dict(
        halted=False,
        autonomy=Autonomy.AUTO_STAGING,
        allowed_actions=frozenset(ActionType),
        planner_strategy=PlannerStrategy.LIVE_STATE,
    )
    return AgentControls(**{**base, **kw})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("which flags haven't changed in 30 days?", timedelta(days=30)),
        ("stale flags", DEFAULT_WINDOW),
        ("clean up flags not touched in 2 weeks", timedelta(weeks=2)),
        ("any unused flags in the last 6h", timedelta(hours=6)),
        ("roll out new_onboarding to 20% of beta testers", None),
        ("what changed in prod today?", None),
    ],
)
def test_parse_stale_query__text__window_or_none(text, expected):
    # Given / When / Then
    assert parse_stale_query(text) == expected


def test_humanise__durations__readable():
    # Given / When / Then
    assert humanise(timedelta(days=45)) == "45 days"
    assert humanise(timedelta(hours=5)) == "5 hours"
    assert humanise(timedelta(seconds=5)) == "1 minute"


def test_classify__mixed_flags__only_boring_ones_are_stale():
    # Given
    features = [
        feature(1, "dark_mode"),  # on everywhere, old -> stale
        feature(2, "legacy_banner"),  # off everywhere, old -> stale
        feature(3, "new_onboarding"),  # segment override -> kept
        feature(4, "checkout_v2"),  # on only in staging -> kept
        feature(5, "ai_search"),  # changed recently -> kept
        feature(6, "guildgate_kill_switch"),  # agent control -> kept
        feature(7, "quest_onboarding", type="MULTIVARIATE"),  # experiment -> kept
        feature(8, "old_archived", is_archived=True),  # already archived -> ignored
    ]
    staging = [
        state(1, True),
        state(2, False),
        state(3, False),
        state(3, True, feature_segment=11),
        state(4, True),
        state(5, False, RECENT),
        state(6, False),
        state(7, True),
        state(8, False),
    ]
    production = [
        state(1, True),
        state(2, False),
        state(3, False),
        state(4, False),
        state(5, False),
        state(6, False),
        state(7, True),
        state(8, False),
    ]

    # When
    report = classify(
        features, {"staging": staging, "production": production}, timedelta(days=30), NOW
    )

    # Then
    assert [(f.feature, f.enabled) for f in report.stale] == [
        ("dark_mode", True),
        ("legacy_banner", False),
    ]
    kept = dict(report.kept)
    assert kept["new_onboarding"].startswith("still targeted")
    assert kept["checkout_v2"] == "rollout in progress (on only in staging)"
    assert kept["ai_search"] == "changed 3 hours ago"
    assert kept["guildgate_kill_switch"] == "controls Guildgate itself"
    assert "experiment" in kept["quest_onboarding"]
    assert "old_archived" not in kept
    assert report.stale[0].idle == timedelta(days=45)


def test_classify__identity_override__kept():
    # Given
    features = [feature(1, "dark_mode")]
    states = {"staging": [state(1, True), state(1, False, identity=99)]}

    # When
    report = classify(features, states, timedelta(days=30), NOW)

    # Then
    assert report.stale == []
    assert report.kept == [("dark_mode", "still targeted (identity overrides in staging)")]


def test_cleanup_plan__stale_flags__archive_actions_and_reasons():
    # Given
    features = [feature(1, "dark_mode"), feature(2, "ai_search")]
    states = {"staging": [state(1, True), state(2, True, RECENT)]}
    report = classify(features, states, timedelta(days=30), NOW)

    # When
    plan = cleanup_plan(report)

    # Then
    assert [a.type for a in plan.actions] == [ActionType.ARCHIVE_FEATURE]
    assert plan.actions[0].feature == "dark_mode"
    assert "fully rolled out" in plan.rationale and "`ai_search`" in plan.rationale
    assert plan.summary == "Archive 1 stale flag(s) not changed in 30 days"


def test_cleanup_plan__nothing_stale__no_actions():
    # Given
    report = classify(
        [feature(1, "ai_search")], {"staging": [state(1, True, RECENT)]}, timedelta(days=30), NOW
    )

    # When
    plan = cleanup_plan(report)

    # Then
    assert plan.actions == []
    assert plan.summary.startswith("No stale flags")


def _archive(name: str = "dark_mode") -> ChangePlan:
    return ChangePlan(
        summary="Archive",
        rationale="Stale.",
        actions=[Action(type=ActionType.ARCHIVE_FEATURE, feature=name)],
    )


def test_policy_archive__from_planner__blocked():
    # Given / When
    decision = evaluate(_archive(), controls(), **ENVS)

    # Then
    assert not decision.allowed
    assert "only the stale-flag cleanup" in decision.reasons[0]


def test_policy_archive__from_cleanup__medium_risk_needs_approval_even_in_auto_staging():
    # Given / When
    decision = evaluate(_archive(), controls(), cleanup=True, **ENVS)

    # Then
    assert decision.allowed
    assert decision.risk == RiskLevel.MEDIUM
    assert decision.requires_approval


def test_policy_archive__agent_control_flag__blocked():
    # Given / When
    decision = evaluate(_archive("guildgate_kill_switch"), controls(), cleanup=True, **ENVS)

    # Then
    assert not decision.allowed


def test_policy_unarchive__only_in_rollback():
    # Given
    plan = ChangePlan(
        summary="Undo",
        rationale="x",
        actions=[Action(type=ActionType.UNARCHIVE_FEATURE, feature="dark_mode")],
    )

    # When / Then
    assert not evaluate(plan, controls(), **ENVS).allowed
    assert evaluate(plan, controls(), rollback=True, **ENVS).allowed


def test_rollback_actions__archive_receipt__unarchive():
    # Given
    action = Action(type=ActionType.ARCHIVE_FEATURE, feature="dark_mode")
    receipt = Receipt(
        plan_id="p",
        dry_run=False,
        results=[
            ActionResult(
                action=action, ok=True, before={"is_archived": False}, after={"is_archived": True}
            )
        ],
    )

    # When
    actions = rollback_actions(receipt)

    # Then
    assert actions == [Action(type=ActionType.UNARCHIVE_FEATURE, feature="dark_mode")]


def test_describe__archive_actions__readable():
    # Given / When / Then
    assert "Archive" in describe(Action(type=ActionType.ARCHIVE_FEATURE, feature="x"))
    assert "Un-archive" in describe(Action(type=ActionType.UNARCHIVE_FEATURE, feature="x"))


class FakeAdmin:
    def __init__(self) -> None:
        self.archived: dict[int, bool] = {}

    async def feature_rows(self):
        return [feature(1, "dark_mode"), feature(2, "ai_search")]

    async def environment(self, name):
        return Environment(id=1, name=name, api_key=f"key-{name}")

    async def feature_states(self, key):
        return [state(1, True), state(2, True, datetime.now(UTC).isoformat())]

    async def feature(self, name):
        return Feature(id={"dark_mode": 1, "ai_search": 2}[name], name=name, type="STANDARD")

    async def set_archived(self, fid, archived):
        self.archived[fid] = archived
        return {"id": fid, "is_archived": archived}


class FakeControls:
    def __init__(self, value):
        self.value = value

    async def for_guild(self, guild_id, *, fresh=False):
        return self.value


@pytest.fixture
def steward(tmp_path) -> Steward:
    return Steward(
        SimpleNamespace(promote_from="staging", promote_to="production", **ENVS),  # type: ignore[arg-type]
        admin=FakeAdmin(),  # type: ignore[arg-type]
        planner=None,  # type: ignore[arg-type]
        controls=FakeControls(controls()),  # type: ignore[arg-type]
        store=ApprovalStore(str(tmp_path / "plans.db")),
    )


async def test_stale_cleanup__approve_then_rollback__archived_then_restored(steward):
    # Given
    proposal = await steward.stale_cleanup(guild_id=1, requester_id=42)
    pid = proposal.stored.id

    # When
    dry = await steward.preview(pid)
    applied = await steward.approve(pid, approver_id=9, guild_id=1)
    undo = await steward.rollback(pid, guild_id=1, requester_id=42)
    await steward.approve(undo.stored.id, approver_id=9, guild_id=1)

    # Then
    assert proposal.stored.status == PlanStatus.PENDING  # never auto-applied
    assert [a.feature for a in proposal.stored.plan.actions] == ["dark_mode"]
    assert dry.dry_run and steward.admin.archived == {1: False}
    assert applied.status == PlanStatus.APPLIED
    assert applied.receipt.results[0].after == {"feature": "dark_mode", "is_archived": True}
    assert undo.stored.plan.actions[0].type == ActionType.UNARCHIVE_FEATURE


async def test_executor__archive_dry_run__nothing_changed():
    # Given
    admin = FakeAdmin()
    plan = _archive()

    # When
    receipt = await Executor(admin).run("p", plan, dry_run=True)  # type: ignore[arg-type]

    # Then
    assert receipt.ok and admin.archived == {}


def test_http_stale_cleanup__agent_token__pending_plan(steward):
    # Given
    from fastapi.testclient import TestClient

    from guildgate.server import create_app

    client = TestClient(create_app(webhook_secret="", steward=steward, api_token="agent"))

    # When
    response = client.post(
        "/api/cleanup/stale",
        headers={"Authorization": "Bearer agent"},
        json={"guild_id": 1, "requester_id": 1, "days": 30},
    )

    # Then
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending"
    assert body["plan"]["actions"][0]["type"] == "archive_feature"


def test_classify__same_state_different_values__kept():
    # Given: off everywhere, but staging has different banner text
    features = [feature(1, "pricing_banner")]
    states = {
        "staging": [state(1, False, feature_state_value="Winter sale")],
        "production": [state(1, False)],
    }

    # When
    report = classify(features, states, timedelta(days=30), NOW)

    # Then
    assert report.stale == []
    assert report.kept == [("pricing_banner", "value differs between environments")]
