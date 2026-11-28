import hashlib
import hmac
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from guildgate.agent_controls import Autonomy, PlannerStrategy, parse_controls
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.evals.checker import load_fixture
from guildgate.models import ActionType, ChangePlan, PolicyDecision, RiskLevel
from guildgate.planner import Planner, render_context
from guildgate.rolesync import traits_for
from guildgate.server import _plan_json, create_app, describe_webhook


class FakeFlags:
    def __init__(self, enabled: dict[str, bool], values: dict[str, str]) -> None:
        self.enabled, self.values = enabled, values

    def is_feature_enabled(self, name: str) -> bool:
        return self.enabled.get(name, False)

    def get_feature_value(self, name: str):
        return self.values.get(name)


def test_parse_controls__values_from_flags__parsed():
    # Given
    flags = FakeFlags(
        {"guildgate_kill_switch": False},
        {
            "guildgate_autonomy": "auto_staging",
            "guildgate_allowed_actions": "kill_switch, set_enabled, nonsense",
            "guildgate_planner_strategy": "stale_catalogue",
        },
    )

    # When
    controls = parse_controls(flags)

    # Then
    assert controls.autonomy == Autonomy.AUTO_STAGING
    assert controls.allowed_actions == {ActionType.KILL_SWITCH, ActionType.SET_ENABLED}
    assert controls.planner_strategy == PlannerStrategy.STALE_CATALOGUE


def test_parse_controls__unknown_autonomy__fails_closed_to_suggest():
    # Given / When
    controls = parse_controls(FakeFlags({}, {"guildgate_autonomy": "yolo"}))

    # Then
    assert controls.autonomy == Autonomy.SUGGEST


def test_render_context__stale_catalogue__hides_flag_state():
    # Given
    snapshot = load_fixture()

    # When
    stale = render_context(snapshot, PlannerStrategy.STALE_CATALOGUE)
    live = render_context(snapshot, PlannerStrategy.LIVE_STATE)

    # Then
    assert "Black Friday" not in stale and "Black Friday" in live
    assert "new_onboarding" in stale


async def test_planner__structured_output__returns_plan_and_usage():
    # Given
    expected = ChangePlan(summary="Turn it on", rationale="asked")
    calls = {}

    async def parse(**kwargs):
        calls.update(kwargs)
        return SimpleNamespace(
            stop_reason="end_turn",
            parsed_output=expected,
            usage=SimpleNamespace(input_tokens=100, output_tokens=20),
        )

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    planner = Planner(client, model="claude-opus-5-5")

    # When
    result = await planner.plan("turn on dark_mode", load_fixture(), PlannerStrategy.LIVE_STATE)

    # Then
    assert result.plan == expected
    assert result.input_tokens == 100
    assert calls["output_format"] is ChangePlan
    assert calls["model"] == "claude-opus-5-5"


async def test_planner__refusal__returns_clarification_plan():
    # Given
    async def parse(**kwargs):
        return SimpleNamespace(
            stop_reason="refusal",
            parsed_output=None,
            usage=SimpleNamespace(input_tokens=1, output_tokens=0),
        )

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))

    # When
    result = await Planner(client).plan("x", load_fixture(), PlannerStrategy.LIVE_STATE)

    # Then
    assert result.refused
    assert result.plan.clarification_needed


def test_approval_store__decide_twice__second_decision_ignored(tmp_path):
    # Given
    store = ApprovalStore(str(tmp_path / "db.sqlite3"))
    stored = store.create(
        guild_id=1,
        requester_id=2,
        request="r",
        plan=ChangePlan(summary="s", rationale="r"),
        decision=PolicyDecision(risk=RiskLevel.LOW, requires_approval=True, allowed=True),
    )

    # When
    first = store.decide(stored.id, PlanStatus.APPROVED, 3)
    second = store.decide(stored.id, PlanStatus.REJECTED, 4)

    # Then
    assert first and not second
    assert store.get(stored.id).status == PlanStatus.APPROVED


def test_plan_json__discord_snowflakes__preserve_all_digits(tmp_path):
    store = ApprovalStore(str(tmp_path / "db.sqlite3"))
    stored = store.create(
        guild_id=123456789012345678,
        requester_id=987654321098765432,
        request="r",
        plan=ChangePlan(summary="s", rationale="r"),
        decision=PolicyDecision(risk=RiskLevel.LOW, requires_approval=True, allowed=True),
    )

    payload = _plan_json(stored)

    assert payload["guild_id"] == "123456789012345678"
    assert payload["requester_id"] == "987654321098765432"


def test_traits_for__role_removed__trait_false():
    # Given / When
    traits = traits_for({"Beta Tester"}, {"Beta Tester": "beta_tester", "Supporter": "supporter"})

    # Then
    assert traits == {"beta_tester": True, "supporter": False}


WEBHOOK = {
    "event_type": "FLAG_UPDATED",
    "data": {
        "changed_by": "captain@example.com",
        "new_state": {
            "enabled": True,
            "feature_state_value": None,
            "feature_segment": None,
            "identity_identifier": None,
            "feature": {"name": "dark_mode"},
            "environment": {"name": "staging"},
        },
        "previous_state": {
            "enabled": False,
            "feature_state_value": None,
            "feature_segment": None,
            "identity_identifier": None,
        },
    },
}


def test_describe_webhook__flag_updated__before_and_after():
    # Given / When
    summary = describe_webhook(WEBHOOK)

    # Then
    assert summary == {
        "title": "`dark_mode` changed in staging",
        "feature": "dark_mode",
        "environment": "staging",
        "scope": "",
        "before": "OFF",
        "after": "ON",
        "by": "captain@example.com",
    }


def test_flagsmith_webhook__signed__recorded_in_change_log(tmp_path):
    # Given
    from guildgate.changelog import ChangeLog, parse_audit_query

    log = ChangeLog(str(tmp_path / "c.sqlite3"))
    client = TestClient(create_app(webhook_secret="s3cret", changelog=log))
    body = json.dumps(WEBHOOK).encode()
    signature = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()

    # When
    client.post("/webhooks/flagsmith", content=body, headers={"X-Flagsmith-Signature": signature})
    query = parse_audit_query("what changed in staging today?")

    # Then
    changes = log.since(query.since, query.environment)
    assert [(c.feature, c.before, c.after, c.changed_by) for c in changes] == [
        ("dark_mode", "OFF", "ON", "captain@example.com")
    ]
    assert log.since(query.since, "production") == []


def test_console_and_demo__served():
    # Given
    client = TestClient(create_app(webhook_secret=""))

    # When
    console = client.get("/")
    script = client.get("/static/app.js")

    # Then
    assert console.status_code == 200 and "Guildgate Console" in console.text
    assert script.status_code == 200 and "views.overview" in script.text


def test_render_demo__flags_injected_safely():
    # Given
    from guildgate.server import render_demo

    # When
    page = render_demo(42, {"dark_mode": {"enabled": True, "value": "</script><b>"}})

    # Then
    assert "__GUILDGATE_DATA__" not in page
    assert "</script><b>" not in page
    assert '"member": "42"' in page


def test_flagsmith_webhook__bad_signature__rejected():
    # Given
    client = TestClient(create_app(webhook_secret="s3cret"))
    body = json.dumps(WEBHOOK).encode()

    # When
    bad = client.post(
        "/webhooks/flagsmith", content=body, headers={"X-Flagsmith-Signature": "nope"}
    )
    good = client.post(
        "/webhooks/flagsmith",
        content=body,
        headers={"X-Flagsmith-Signature": hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()},
    )

    # Then
    assert bad.status_code == 401
    assert good.status_code == 200
