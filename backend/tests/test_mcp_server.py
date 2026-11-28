"""The MCP server lets agents propose and follow up, never approve."""

import httpx
import pytest
import respx

from guildgate import mcp_server
from guildgate.mcp_server import AGENT_REQUESTER_ID, mcp

BASE = "http://gg.test"
PLAN = {
    "id": "ab12cd34",
    "status": "pending",
    "plan": {
        "summary": "Roll out new_onboarding to 20% of Beta testers in staging",
        "rationale": "As asked.",
        "actions": [{"type": "set_segment_override", "feature": "new_onboarding"}],
        "clarification_needed": None,
    },
    "decision": {"risk": "low", "allowed": True, "reasons": []},
    "receipt": None,
}


@pytest.fixture(autouse=True)
def guildgate_url(monkeypatch):
    monkeypatch.setenv("GUILDGATE_MCP_URL", BASE)


async def test_tools__listed__no_way_to_approve_or_vote():
    # Given / When
    names = {tool.name for tool in await mcp.list_tools()}

    # Then
    assert names == {
        "propose_flag_change",
        "propose_stale_flag_cleanup",
        "get_plan",
        "dry_run",
        "list_plans",
        "agent_controls",
        "what_changed",
    }
    assert not any(word in n for n in names for word in ("approve", "vote", "reject", "kill"))


@respx.mock
async def test_propose_flag_change__plan_created__waits_for_a_human():
    # Given
    route = respx.post(f"{BASE}/api/plans").mock(return_value=httpx.Response(200, json=PLAN))

    # When
    result = await mcp_server.propose_flag_change("roll out new_onboarding to 20%")

    # Then
    sent = route.calls[0].request
    assert b'"requester_id":%d' % AGENT_REQUESTER_ID in sent.content.replace(b" ", b"")
    assert result["plan_id"] == "ab12cd34"
    assert result["status"] == "pending"
    assert "human" in result["next_step"]


@pytest.mark.parametrize(
    ("status", "phrase"),
    [
        ("blocked", "Blocked by policy"),
        ("applied", "Applied"),
        ("superseded", "revised plan"),
        ("rejected", "No action needed"),
    ],
)
@respx.mock
async def test_get_plan__each_status__explains_next_step(status, phrase):
    # Given
    respx.get(f"{BASE}/api/plans/ab12cd34").mock(
        return_value=httpx.Response(200, json={**PLAN, "status": status})
    )
    respx.get(f"{BASE}/api/plans/ab12cd34/review").mock(
        return_value=httpx.Response(200, json={"verdict": "gathering", "total": 3})
    )

    # When
    result = await mcp_server.get_plan("ab12cd34")

    # Then
    assert phrase in result["next_step"]
    assert result["community_review"]["verdict"] == "gathering"


@respx.mock
async def test_dry_run__receipt__before_and_after():
    # Given
    respx.post(f"{BASE}/api/plans/ab12cd34/dry-run").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "action": {"type": "set_value", "feature": "f", "environment": "staging"},
                        "ok": True,
                        "before": {"v": 1},
                        "after": {"v": 2},
                    }
                ]
            },
        )
    )

    # When
    result = await mcp_server.dry_run("ab12cd34")

    # Then
    assert result["ok"] is True
    assert result["changes"][0]["before"] == {"v": 1}
    assert result["changes"][0]["after"] == {"v": 2}


@respx.mock
async def test_list_plans_controls_and_changes__api__passed_through():
    # Given
    respx.get(f"{BASE}/api/plans").mock(return_value=httpx.Response(200, json=[PLAN]))
    respx.get(url__regex=rf"{BASE}/api/controls/\d+").mock(
        return_value=httpx.Response(200, json={"halted": False})
    )
    respx.post(f"{BASE}/api/changes/ask").mock(
        return_value=httpx.Response(200, json={"answer": "nothing"})
    )

    # When / Then
    assert (await mcp_server.list_plans(500))[0]["plan_id"] == "ab12cd34"
    assert await mcp_server.agent_controls() == {"halted": False}
    assert await mcp_server.what_changed() == {"answer": "nothing"}


@respx.mock
async def test_propose_flag_change__guildgate_refuses__error_explains():
    # Given
    respx.post(f"{BASE}/api/plans").mock(
        return_value=httpx.Response(401, json={"detail": "missing or wrong bearer token"})
    )

    # When / Then
    with pytest.raises(ValueError, match="401.*bearer token"):
        await mcp_server.propose_flag_change("anything")
