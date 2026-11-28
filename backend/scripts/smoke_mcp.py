"""Smoke test of the Guildgate MCP server with a real MCP client over stdio.

Starts `python -m guildgate.mcp_server` the way Claude Code or Cursor would, lists its
tools, proposes a change and reads it back. Needs a running Guildgate (GUILDGATE_MCP_URL,
default http://localhost:8080) and GUILDGATE_API_TOKEN in .env.

    uv run python scripts/smoke_mcp.py "set pricing_banner to Spring sale in staging"
"""

from __future__ import annotations

import asyncio
import json
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _payload(result) -> dict:
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    return json.loads(result.content[0].text)


async def main(request: str) -> int:
    server = StdioServerParameters(command=sys.executable, args=["-m", "guildgate.mcp_server"])
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = sorted(t.name for t in (await session.list_tools()).tools)
        print("tools:", ", ".join(tools))

        proposed = _payload(await session.call_tool("propose_flag_change", {"request": request}))
        print(f"proposed plan {proposed['plan_id']} [{proposed['status']}, {proposed['risk']}]")
        print("  ", proposed["summary"])
        print("  next:", proposed["next_step"])

        followed = _payload(await session.call_tool("get_plan", {"plan_id": proposed["plan_id"]}))
        review = followed["community_review"]
        print(f"get_plan: {followed['status']}; vote {review['total']}/{review['quorum']}")
        ok = proposed["status"] in ("pending", "blocked") and "approve" not in " ".join(tools)
        print("OK" if ok else "UNEXPECTED")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(
        asyncio.run(main(" ".join(sys.argv[1:]) or "set pricing_banner to Spring sale in staging"))
    )
