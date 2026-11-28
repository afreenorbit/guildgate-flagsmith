"""Guildgate as an MCP server: coding agents propose flag changes, humans approve them.

Claude Code, Cursor or any MCP client can ask Guildgate to change a Flagsmith flag. The
request goes through the same path as a Discord message: live state from Flagsmith, a
plan, the deterministic policy, the community vote if it's on, and a Release Captain's
approval in Discord or the console. The plan card is posted to Discord's #audit channel.

The agent can propose, dry-run and follow up. It **cannot approve, vote, reject, roll
back or flip the kill switch**: those tools don't exist here, on purpose. That is where
the agent stops and a person decides.

It talks to a running Guildgate over its HTTP API, so it works against any deployment:

    GUILDGATE_MCP_URL=http://localhost:8080   (default)
    GUILDGATE_API_TOKEN=...                   (the same token as the console)

    claude mcp add guildgate -- uv --directory backend run python -m guildgate.mcp_server
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from guildgate.config import get_settings

# Plans an agent proposes are recorded with this requester id, so receipts and the
# four-eyes rule can tell them apart from people (Discord ids are never this small).
AGENT_REQUESTER_ID = 1

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

mcp = MCPServer(
    name="guildgate",
    instructions=(
        "Guildgate changes Flagsmith feature flags safely. Use propose_flag_change for any "
        "flag change; nothing is applied until a human approves it in Discord. Tell the "
        "user the plan id and that it is waiting for approval. Use get_plan to follow up."
    ),
)


def _client() -> httpx.AsyncClient:
    settings = get_settings()
    return httpx.AsyncClient(
        base_url=os.environ.get("GUILDGATE_MCP_URL", "http://localhost:8080"),
        headers={"Authorization": f"Bearer {settings.api_token}"},
        timeout=180,
    )


async def _call(method: str, path: str, **kwargs: Any) -> Any:
    async with _client() as client:
        response = await client.request(method, path, **kwargs)
    if response.status_code >= 400:
        detail = response.json().get("detail") if response.content else None
        raise ValueError(f"Guildgate refused ({response.status_code}): {detail or response.text}")
    return response.json()


def _summary(plan: dict[str, Any]) -> dict[str, Any]:
    """What an agent needs, without Guildgate's internals."""
    receipt = plan.get("receipt") or {}
    return {
        "plan_id": plan["id"],
        "status": plan["status"],
        "summary": plan["plan"]["summary"],
        "rationale": plan["plan"]["rationale"],
        "actions": plan["plan"]["actions"],
        "question": plan["plan"].get("clarification_needed"),
        "risk": plan["decision"]["risk"],
        "allowed": plan["decision"]["allowed"],
        "policy": plan["decision"]["reasons"],
        "applied": [
            {"action": r["action"]["type"], "feature": r["action"].get("feature"), "ok": r["ok"]}
            for r in receipt.get("results", [])
        ],
        "next_step": _next_step(plan),
    }


def _next_step(plan: dict[str, Any]) -> str:
    match plan["status"]:
        case "pending":
            return "Waiting for a human: community vote (if on) and a Release Captain's approval."
        case "blocked":
            return "Blocked by policy; read `policy` and `question`, then propose again."
        case "applied":
            return "Applied in Flagsmith."
        case "superseded":
            return "The community asked for changes; a revised plan replaced this one."
        case other:
            return f"No action needed ({other})."


@mcp.tool()
async def propose_flag_change(request: str) -> dict[str, Any]:
    """Ask Guildgate to change Flagsmith flags, in plain English.

    Example: "roll out new_onboarding to 20% of beta testers in staging". Guildgate reads
    live flag state, drafts a plan, checks it against policy and posts it to Discord for
    approval. Nothing changes until a human approves.
    """
    settings = get_settings()
    plan = await _call(
        "POST",
        "/api/plans",
        json={
            "guild_id": settings.discord_guild_id or 1,
            "requester_id": AGENT_REQUESTER_ID,
            "request": request,
        },
    )
    return _summary(plan)


@mcp.tool()
async def propose_stale_flag_cleanup(days: float = 30) -> dict[str, Any]:
    """Find flags nobody changed in `days` days and propose archiving them.

    Deterministic, no model: a flag is stale only if it is unchanged, has no overrides
    and is in the same state in every managed environment. The plan goes to Discord for
    a human approval, like every other plan; nothing is archived until then.
    """
    settings = get_settings()
    plan = await _call(
        "POST",
        "/api/cleanup/stale",
        json={
            "guild_id": settings.discord_guild_id or 1,
            "requester_id": AGENT_REQUESTER_ID,
            "days": days,
        },
    )
    return _summary(plan)


@mcp.tool(annotations=READ_ONLY)
async def get_plan(plan_id: str) -> dict[str, Any]:
    """Status of a plan, the community vote so far and, once applied, what changed."""
    plan = await _call("GET", f"/api/plans/{plan_id}")
    result = _summary(plan)
    result["community_review"] = await _call("GET", f"/api/plans/{plan_id}/review")
    return result


@mcp.tool(annotations=READ_ONLY)
async def dry_run(plan_id: str) -> dict[str, Any]:
    """What a plan would change in Flagsmith, before and after, without applying it."""
    receipt = await _call("POST", f"/api/plans/{plan_id}/dry-run")
    return {
        "ok": receipt["ok"] if "ok" in receipt else all(r["ok"] for r in receipt["results"]),
        "changes": [
            {
                "action": r["action"]["type"],
                "feature": r["action"].get("feature"),
                "environment": r["action"].get("environment"),
                "before": r.get("before"),
                "after": r.get("after"),
                "error": r.get("error"),
            }
            for r in receipt["results"]
        ],
    }


@mcp.tool(annotations=READ_ONLY)
async def list_plans(limit: int = 10) -> list[dict[str, Any]]:
    """The most recent plans, newest first."""
    plans = await _call("GET", "/api/plans", params={"limit": max(1, min(limit, 50))})
    return [
        {"plan_id": p["id"], "status": p["status"], "summary": p["plan"]["summary"]} for p in plans
    ]


@mcp.tool(annotations=READ_ONLY)
async def agent_controls() -> dict[str, Any]:
    """Guildgate's own flags: kill switch, autonomy, allowed actions, community review."""
    settings = get_settings()
    return await _call("GET", f"/api/controls/{settings.discord_guild_id or 1}")


@mcp.tool(annotations=READ_ONLY)
async def what_changed(question: str = "what changed in production today?") -> dict[str, Any]:
    """Answer questions about recent flag changes from Flagsmith's webhook change log."""
    return await _call("POST", "/api/changes/ask", json={"question": question})


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
