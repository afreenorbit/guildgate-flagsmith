"""The Groq planner over the real Groq SDK, with the network replaced by a mock."""

import json

import groq
import httpx

from guildgate.agent_controls import PlannerStrategy
from guildgate.config import Settings
from guildgate.evals.checker import load_fixture
from guildgate.planner import GroqPlanner, Planner

GOOD = {
    "summary": "Turn on dark_mode for Staff in staging",
    "rationale": "asked",
    "actions": [
        {
            "type": "set_segment_override",
            "feature": "dark_mode",
            "environment": "staging",
            "segment": "Staff",
            "enabled": True,
        }
    ],
    "clarification_needed": None,
}


def completion(content: str) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "openai/gpt-oss-120b",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980},
    }


def make_planner(replies: list[str], sent: list[dict]) -> GroqPlanner:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=completion(replies[len(sent) - 1]))

    client = groq.AsyncGroq(
        api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return GroqPlanner(client, model="openai/gpt-oss-120b", effort="medium")


async def test_groq_planner__valid_json__parsed_with_schema_request():
    # Given
    sent: list[dict] = []
    planner = make_planner([json.dumps(GOOD)], sent)

    # When
    result = await planner.plan(
        "turn on dark mode for staff", load_fixture(), PlannerStrategy.LIVE_STATE
    )

    # Then
    assert result.plan.actions[0].segment == "Staff"
    assert (result.input_tokens, result.output_tokens) == (900, 80)
    body = sent[0]
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["response_format"]["type"] == "json_schema"
    assert "actions" in body["response_format"]["json_schema"]["schema"]["properties"]
    assert body["reasoning_effort"] == "medium"
    assert body["messages"][0]["role"] == "system"


async def test_groq_planner__bad_json_then_good__repairs_once():
    # Given
    sent: list[dict] = []
    planner = make_planner(['{"summary": 1}', json.dumps(GOOD)], sent)

    # When
    result = await planner.plan("x", load_fixture(), PlannerStrategy.STALE_CATALOGUE)

    # Then
    assert len(sent) == 2
    assert "doesn't match the schema" in sent[1]["messages"][-1]["content"]
    assert result.plan.summary.startswith("Turn on dark_mode")
    assert result.input_tokens == 1800


async def test_groq_planner__never_valid__returns_clarification():
    # Given
    sent: list[dict] = []
    planner = make_planner(["not json", "still not json"], sent)

    # When
    result = await planner.plan("x", load_fixture(), PlannerStrategy.STALE_CATALOGUE)

    # Then
    assert result.plan.clarification_needed
    assert not result.plan.actions


def test_from_settings__only_groq_key__picks_groq():
    # Given / When
    planner = Planner.from_settings(Settings(GROQ_API_KEY="g", ANTHROPIC_API_KEY=""))
    claude = Planner.from_settings(Settings(GROQ_API_KEY="g", ANTHROPIC_API_KEY="a"))
    forced = Planner.from_settings(
        Settings(GROQ_API_KEY="g", ANTHROPIC_API_KEY="a", llm_provider="groq")
    )

    # Then
    assert planner.label == "groq/openai/gpt-oss-120b"
    assert claude.label.startswith("anthropic/")
    assert forced.label.startswith("groq/")
