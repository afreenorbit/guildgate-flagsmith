"""Exercise the real Anthropic SDK end to end, with the network replaced by a mock.

This checks what a fake client can't: the SDK accepts our arguments, turns ChangePlan
into a valid structured-output schema, sends the beta headers, and parses a real-shaped
response back into a ChangePlan.
"""

import json

import anthropic
import httpx2

from guildgate.agent_controls import PlannerStrategy
from guildgate.evals.checker import load_fixture
from guildgate.models import ActionType
from guildgate.planner import Planner

PLAN_JSON = {
    "summary": "Roll new_onboarding out to 20% of beta testers in staging",
    "rationale": "Requested rollout.",
    "actions": [
        {
            "type": "set_segment_override",
            "feature": "new_onboarding",
            "environment": "staging",
            "enabled": True,
            "value": None,
            "segment": "Beta testers",
            "percentage": 20,
            "conditions": [],
        }
    ],
    "clarification_needed": None,
}


def _response(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(PLAN_JSON)}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1234, "output_tokens": 56},
        },
    )


async def test_planner__real_sdk_over_mock_transport__sends_schema_and_parses_plan():
    # Given
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return _response(request)

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    planner = Planner(client, model="claude-opus-5-5", effort="medium")

    # When
    result = await planner.plan(
        "roll out new_onboarding to 20% of beta testers", load_fixture(), PlannerStrategy.LIVE_STATE
    )

    # Then: the response was parsed into our model
    assert result.plan.actions[0].type == ActionType.SET_SEGMENT_OVERRIDE
    assert result.plan.actions[0].percentage == 20
    assert (result.input_tokens, result.output_tokens) == (1234, 56)

    # Then: the request is what we intend to send
    request = sent[0]
    body = json.loads(request.content)
    assert request.url.path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in request.headers.get("anthropic-beta", "")
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "medium"
    schema = body["output_config"]["format"]["schema"]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) >= {"summary", "rationale"}
    assert {"actions", "clarification_needed"} <= set(schema["properties"])
    assert "Live project state" in body["messages"][0]["content"]
    assert "thinking" not in body  # Opus 5.5: thinking is always on; effort controls depth


# --- hybrid strategy (run 3) ---------------------------------------------------------


def _fixture():
    from guildgate.evals.checker import load_fixture

    return load_fixture()


def test_relevant_flags__named_flag__only_that_flag():
    # Given / When
    from guildgate.planner import relevant_flags

    found = relevant_flags("Bump the new_onboarding beta rollout in staging by 10%", _fixture())

    # Then
    assert found == {"new_onboarding"}


def test_relevant_flags__spaces_for_underscores_and_segment_overrides():
    # Given / When
    from guildgate.planner import relevant_flags

    banner = relevant_flags("Make production's pricing banner say what staging says", _fixture())
    staff = relevant_flags("Turn on dark_mode for Staff in staging", _fixture())

    # Then
    assert banner == {"pricing_banner"}
    assert "dark_mode" in staff and len(staff) > 1  # flags with a Staff override too


def test_relevant_flags__quantifier__every_flag():
    # Given / When
    from guildgate.planner import relevant_flags

    snapshot = _fixture()
    found = relevant_flags("In staging, turn off everything that is on for Supporters", snapshot)

    # Then
    assert found == set(snapshot.features)


def test_render_context__hybrid__smaller_than_live_state_and_lists_only_relevant_flags():
    # Given
    import json

    from guildgate.agent_controls import PlannerStrategy
    from guildgate.planner import render_context

    snapshot = _fixture()
    request = "Undo the beta rollout of new_onboarding in staging"

    # When
    hybrid = render_context(snapshot, PlannerStrategy.HYBRID, request)
    live = render_context(snapshot, PlannerStrategy.LIVE_STATE, request)

    # Then
    body = json.loads(hybrid.split(":\n", 1)[1])
    assert {f["feature"] for f in body["flags"]} == {"new_onboarding"}
    assert len(hybrid) < len(live)
