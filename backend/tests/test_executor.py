import json

import httpx
import respx

from guildgate.executor import Executor, apply_to_body, to_request_body
from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.models import Action, ActionType, ChangePlan

BASE = "http://flagsmith.test"

FLAG = {
    "environment_default": {"enabled": True, "value": None, "variants": []},
    "segment_overrides": [
        {"segment": {"id": 7}, "priority": 0, "enabled": True, "value": None, "variants": []}
    ],
}


def test_apply_to_body__kill_switch__turns_default_and_overrides_off():
    # Given
    body = to_request_body(FLAG)

    # When
    after = apply_to_body(
        body, Action(type=ActionType.KILL_SWITCH, feature="f", environment="staging")
    )

    # Then
    assert after["environment_default"]["enabled"] is False
    assert all(o["enabled"] is False for o in after["segment_overrides"])
    assert body["environment_default"]["enabled"] is True  # input untouched


def test_apply_to_body__new_segment_override__appended_with_next_priority():
    # Given
    body = to_request_body(FLAG)
    action = Action(
        type=ActionType.SET_SEGMENT_OVERRIDE,
        feature="f",
        environment="staging",
        segment="Supporters",
        enabled=True,
    )

    # When
    after = apply_to_body(body, action, segment_id=9)

    # Then
    assert after["segment_overrides"][-1] == {
        "segment": {"id": 9},
        "enabled": True,
        "priority": 1,
        "value": None,
    }


def test_to_request_body__standard_flag__omits_empty_variants():
    # Given / When: Flagsmith rejects `variants` on non-multivariate flags
    body = to_request_body(FLAG)

    # Then
    assert "variants" not in body["environment_default"]
    assert "variants" not in body["segment_overrides"][0]


def test_apply_to_body__set_value__infers_type():
    # Given
    body = to_request_body(FLAG)

    # When
    after = apply_to_body(
        body, Action(type=ActionType.SET_VALUE, feature="f", environment="staging", value="42")
    )

    # Then
    assert after["environment_default"]["value"] == {"type": "integer", "value": "42"}


def _mock_project(router: respx.Router) -> None:
    router.get(f"{BASE}/api/v1/environments/").respond(
        json={"results": [{"id": 1, "name": "staging", "api_key": "stg"}], "next": None}
    )
    router.get(f"{BASE}/api/v1/projects/1/features/").respond(
        json={"results": [{"id": 3, "name": "new_onboarding", "type": "STANDARD"}], "next": None}
    )
    router.get(f"{BASE}/api/v1/projects/1/segments/").respond(
        json={
            "results": [
                {
                    "id": 7,
                    "name": "Beta testers",
                    "rules": [
                        {
                            "type": "ALL",
                            "rules": [
                                {
                                    "type": "ANY",
                                    "rules": [],
                                    "conditions": [
                                        {
                                            "id": 1,
                                            "operator": "EQUAL",
                                            "property": "beta_tester",
                                            "value": "true",
                                        }
                                    ],
                                }
                            ],
                            "conditions": [],
                        }
                    ],
                }
            ],
            "next": None,
        }
    )
    router.get(f"{BASE}/api/__future__/environments/stg/features/3/").respond(json=FLAG)


@respx.mock
async def test_executor__percentage_rollout__creates_split_segment_and_overrides_it():
    # Given
    _mock_project(respx.mock)
    create = respx.post(f"{BASE}/api/v1/projects/1/segments/").respond(
        json={"id": 11, "name": "Beta testers (30%)", "rules": []}
    )
    put = respx.put(f"{BASE}/api/__future__/environments/stg/features/3/").respond(json=FLAG)
    admin = FlagsmithAdmin(BASE, "key", 1)
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature="new_onboarding",
                environment="staging",
                segment="Beta testers",
                percentage=30,
            )
        ],
    )

    # When
    receipt = await Executor(admin).run("p1", plan, dry_run=False)

    # Then
    assert receipt.ok
    created = json.loads(create.calls.last.request.content)
    assert created["name"] == "Beta testers (30%)"
    conditions = [c for rule in created["rules"] for r in rule["rules"] for c in r["conditions"]]
    assert {"operator": "PERCENTAGE_SPLIT", "property": None, "value": "30"} in conditions
    assert {"operator": "EQUAL", "property": "beta_tester", "value": "true"} in conditions
    sent = json.loads(put.calls.last.request.content)
    assert {
        "segment": {"id": 11},
        "enabled": True,
        "priority": 1,
        "value": None,
    } in sent["segment_overrides"]


@respx.mock
async def test_executor__dry_run__writes_nothing():
    # Given
    _mock_project(respx.mock)
    writes = respx.route(method__in=["POST", "PUT", "PATCH", "DELETE"]).respond(500)
    admin = FlagsmithAdmin(BASE, "key", 1)
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(type=ActionType.KILL_SWITCH, feature="new_onboarding", environment="staging")
        ],
    )

    # When
    receipt = await Executor(admin).run("p1", plan, dry_run=True)

    # Then
    assert receipt.ok and receipt.dry_run
    assert not writes.called
    assert receipt.results[0].after["environment_default"]["enabled"] is False


@respx.mock
async def test_executor__api_error__stops_and_reports():
    # Given
    respx.get(f"{BASE}/api/v1/environments/").mock(return_value=httpx.Response(403, text="nope"))
    admin = FlagsmithAdmin(BASE, "key", 1)
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(type=ActionType.KILL_SWITCH, feature="x", environment="staging"),
            Action(type=ActionType.KILL_SWITCH, feature="y", environment="staging"),
        ],
    )

    # When
    receipt = await Executor(admin).run("p1", plan, dry_run=False)

    # Then
    assert not receipt.ok
    assert len(receipt.results) == 1
    assert "403" in receipt.results[0].error
