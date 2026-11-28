"""End-to-end smoke test of a *running* Guildgate HTTP server and Flagsmith.

No Discord and no Claude needed. It checks:

1. /healthz
2. the Steward API rejects a missing token and reads the agent's controls from Flagsmith
3. a Flagsmith environment webhook (created here if missing) reaches /webhooks/flagsmith
   with a valid signature, after a real flag change in staging
4. the demo page renders flags for a Discord member identity

    uv run python scripts/smoke_http.py                       # local docker compose
    uv run python scripts/smoke_http.py --guildgate https://gg.example.com \
        --webhook-url https://gg.example.com/webhooks/flagsmith
"""

from __future__ import annotations

import argparse
import asyncio
import time

import httpx

from guildgate.config import get_settings
from guildgate.flagsmith_admin import FlagsmithAdmin

OK, FAIL = "[ok]  ", "[FAIL]"  # plain ASCII: Windows consoles can't print emoji


def report(ok: bool, what: str, detail: str = "") -> bool:
    print(f"{OK if ok else FAIL} {what}{(' - ' + detail) if detail else ''}")
    return ok


async def ensure_webhook(admin: FlagsmithAdmin, api_key: str, url: str, secret: str) -> None:
    hooks = await admin._request("GET", f"/api/v1/environments/{api_key}/webhooks/")
    hooks = hooks.get("results", hooks) if isinstance(hooks, dict) else hooks
    if any(h.get("url") == url for h in hooks):
        return
    await admin._request(
        "POST",
        f"/api/v1/environments/{api_key}/webhooks/",
        json={"url": url, "enabled": True, "secret": secret},
    )


async def main(guildgate: str, webhook_url: str) -> int:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    auth = {"Authorization": f"Bearer {settings.api_token}"}
    results: list[bool] = []
    async with httpx.AsyncClient(base_url=guildgate, timeout=30) as gg:
        health = (await gg.get("/healthz")).json()
        results.append(report(health.get("status") == "ok", "healthz", str(health)))

        denied = await gg.get("/api/controls/1")
        results.append(report(denied.status_code == 401, "API rejects a missing token"))
        controls = await gg.get("/api/controls/1", headers=auth)
        body = controls.json() if controls.status_code == 200 else {}
        results.append(
            report(
                controls.status_code == 200 and body.get("autonomy") == "approve",
                "agent controls read from Flagsmith",
                str(body),
            )
        )

        staging = await admin.environment("staging")
        await ensure_webhook(admin, staging.api_key, webhook_url, settings.flagsmith_webhook_secret)
        feature = await admin.feature("dark_mode")
        current = await admin.get_flag(staging.api_key, feature.id)
        before = bool(current["environment_default"]["enabled"])
        await admin.patch_flag(
            staging.api_key, feature.id, {"environment_default": {"enabled": not before}}
        )
        seen = False
        for _ in range(30):
            recent = (await gg.get("/webhooks/recent")).json()
            seen = any("dark_mode" in r["title"] for r in recent)
            if seen:
                break
            time.sleep(1)
        await admin.patch_flag(
            staging.api_key, feature.id, {"environment_default": {"enabled": before}}
        )
        results.append(
            report(seen, "Flagsmith webhook delivered and signature accepted", str(recent[:1]))
        )

        answer = (
            await gg.post(
                "/api/changes/ask",
                headers=auth,
                json={"question": "what changed in staging today?"},
            )
        ).json()
        results.append(
            report(
                answer.get("count", 0) >= 1 and "dark_mode" in answer.get("answer", ""),
                "change log answers 'what changed in staging today?'",
                answer.get("answer", "").splitlines()[0] if answer.get("answer") else str(answer),
            )
        )

        servers = await gg.get("/api/servers", headers=auth)
        results.append(report(servers.status_code == 200, "per-server overrides listed"))

        member = await gg.post(
            "/api/members/123456789/roles", headers=auth, json={"roles": ["Beta Tester"]}
        )
        demo = await gg.get("/demo/123456789")
        results.append(
            report(
                member.status_code == 200
                and member.json()["traits"]["beta_tester"] is True
                and demo.status_code == 200
                and "Questboard" in demo.text,
                "role sync + Questboard demo page",
            )
        )
        await gg.post("/api/members/123456789/roles", headers=auth, json={"roles": []})

        console = await gg.get("/")
        results.append(
            report(
                console.status_code == 200 and "Guildgate Console" in console.text,
                "console served at /",
            )
        )
    await admin.aclose()
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--guildgate", default="http://localhost:8080")
    parser.add_argument(
        "--webhook-url",
        default="http://guildgate.internal:8080/webhooks/flagsmith",
        help="URL Flagsmith should call (as seen from the Flagsmith container)",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.guildgate, args.webhook_url)))
