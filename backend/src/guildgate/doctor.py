"""`guildgate doctor`: check an installation and say exactly how to fix what's wrong.

    python -m guildgate.doctor          # CLI
    @guildgate doctor                   # in Discord (Release Captains)

Checks Flagsmith (reachable, Admin API key, project, environments, control flags, SDK
keys, webhooks, the member experiment flag), the model key, and Discord (token, server,
#audit channel, roles, permissions) through the Discord REST API.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from guildgate.agent_controls import ALLOWED_ACTIONS, AUTONOMY, KILL_SWITCH, PLANNER_STRATEGY
from guildgate.config import Settings, get_settings
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError
from guildgate.quest import QUEST_FLAG

DISCORD_API = "https://discord.com/api/v10"
# Discord permission bits Guildgate needs in #audit and the channels it works in.
PERMISSIONS = {
    "View Channel": 1 << 10,
    "Send Messages": 1 << 11,
    "Embed Links": 1 << 14,
    "Read Message History": 1 << 16,
}
ADMINISTRATOR = 1 << 3


@dataclass(frozen=True)
class Check:
    ok: bool
    name: str
    detail: str = ""
    fix: str = ""
    warn: bool = False  # not fatal


def _rows(data) -> list[dict]:
    return data.get("results", []) if isinstance(data, dict) else list(data or [])


async def check_flagsmith(settings: Settings) -> list[Check]:
    out: list[Check] = []
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            health = await http.get(f"{settings.flagsmith_url.rstrip('/')}/health")
        out.append(
            Check(
                health.status_code == 200,
                "Flagsmith reachable",
                settings.flagsmith_url,
                "Start it with `docker compose up -d` or fix GUILDGATE_FLAGSMITH_URL.",
            )
        )
    except httpx.HTTPError as exc:
        return [
            Check(
                False,
                "Flagsmith reachable",
                str(exc),
                "Start it with `docker compose up -d` or fix GUILDGATE_FLAGSMITH_URL.",
            )
        ]

    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        try:
            environments = {e.name: e for e in await admin.environments()}
        except FlagsmithError as exc:
            out.append(
                Check(
                    False,
                    "Admin API key and project",
                    str(exc)[:160],
                    "Create an Admin API key (Organisation settings > API keys) and set "
                    "GUILDGATE_FLAGSMITH_ADMIN_KEY and GUILDGATE_FLAGSMITH_PROJECT_ID.",
                )
            )
            return out
        out.append(
            Check(
                bool(environments),
                "Admin API key and project",
                f"project {settings.flagsmith_project_id}: {len(environments)} environments",
                "Check GUILDGATE_FLAGSMITH_PROJECT_ID (it's in the dashboard URL).",
            )
        )
        missing = [
            n for n in ("staging", "production", "guildgate-control") if n not in environments
        ]
        out.append(
            Check(
                not missing,
                "Environments",
                "missing: " + ", ".join(missing)
                if missing
                else "staging, production, guildgate-control",
                "Run `python -m guildgate.bootstrap --write-env`.",
            )
        )

        keys = {e.api_key: name for name, e in environments.items()}
        for label, key, expected in (
            ("Control SDK key", settings.control_environment_key, "guildgate-control"),
            ("Product SDK key", settings.product_environment_key, "staging"),
        ):
            name = keys.get(key)
            out.append(
                Check(
                    bool(key) and (name == expected or key.startswith("ser.")),
                    label,
                    f"points at {name}"
                    if name
                    else ("server-side key" if key.startswith("ser.") else "not set or unknown"),
                    f"Set it to the {expected} environment key (`python -m guildgate.bootstrap --write-env`).",
                )
            )

        features = {f.name for f in await admin.features()}
        needed = [KILL_SWITCH, AUTONOMY, ALLOWED_ACTIONS, PLANNER_STRATEGY, QUEST_FLAG]
        missing_flags = [f for f in needed if f not in features]
        out.append(
            Check(
                not missing_flags,
                "Guildgate flags",
                "missing: " + ", ".join(missing_flags) if missing_flags else "all present",
                "Run `python -m guildgate.bootstrap`.",
            )
        )

        if "guildgate-control" in environments and KILL_SWITCH in features:
            control = environments["guildgate-control"]
            kill = await admin.feature(KILL_SWITCH)
            halted = (await admin.get_flag(control.api_key, kill.id))["environment_default"][
                "enabled"
            ]
            out.append(
                Check(
                    True,
                    "Kill switch",
                    "ON - the agent is halted" if halted else "off",
                    warn=halted,
                )
            )

        for name in ("staging", "production"):
            if name not in environments:
                continue
            hooks = _rows(
                await admin._request(
                    "GET", f"/api/v1/environments/{environments[name].api_key}/webhooks/"
                )
            )
            out.append(
                Check(
                    bool(hooks) and bool(settings.flagsmith_webhook_secret),
                    f"Webhook ({name})",
                    f"{len(hooks)} webhook(s)" if hooks else "none",
                    "Run `python -m guildgate.bootstrap --webhook-url <url>/webhooks/flagsmith` and set "
                    "GUILDGATE_FLAGSMITH_WEBHOOK_SECRET.",
                    warn=True,
                )
            )
    finally:
        await admin.aclose()
    return out


def check_model(settings: Settings) -> list[Check]:
    provider = settings.llm_provider
    has = {"anthropic": bool(settings.anthropic_api_key), "groq": bool(settings.groq_api_key)}
    if provider == "auto":
        ok = any(has.values())
        detail = (
            "groq"
            if has["groq"] and not has["anthropic"]
            else "anthropic"
            if has["anthropic"]
            else "none"
        )
    else:
        ok = has.get(provider, False)
        detail = provider
    return [
        Check(
            ok,
            "Model key",
            f"provider: {detail}",
            "Set GROQ_API_KEY (free tier) or ANTHROPIC_API_KEY in .env.",
        )
    ]


async def check_discord(settings: Settings) -> list[Check]:
    if not settings.discord_token:
        return [
            Check(
                False,
                "Discord token",
                "not set",
                "Create a bot at discord.com/developers and set GUILDGATE_DISCORD_TOKEN.",
            )
        ]
    headers = {"Authorization": f"Bot {settings.discord_token}"}
    out: list[Check] = []
    async with httpx.AsyncClient(base_url=DISCORD_API, headers=headers, timeout=15) as http:
        me = await http.get("/users/@me")
        if me.status_code != 200:
            return [
                Check(
                    False,
                    "Discord token",
                    f"HTTP {me.status_code}",
                    "The token is invalid; reset it in the Developer Portal.",
                )
            ]
        bot = me.json()
        out.append(Check(True, "Discord token", f"logged in as {bot['username']}"))
        app = await http.get("/applications/@me")
        if app.status_code == 200:
            flags = app.json().get("flags", 0)
            members_intent = bool(flags & ((1 << 14) | (1 << 15)))
            out.append(
                Check(
                    members_intent,
                    "Server Members intent",
                    "on" if members_intent else "off",
                    "Developer Portal > Bot > Privileged Gateway Intents > Server Members.",
                    warn=True,
                )
            )

        guild_id = settings.discord_guild_id
        guild = await http.get(f"/guilds/{guild_id}")
        if guild.status_code != 200:
            out.append(
                Check(
                    False,
                    "Server",
                    f"can't see guild {guild_id}",
                    "Invite the bot to your server and set GUILDGATE_DISCORD_GUILD_ID.",
                )
            )
            return out
        out.append(Check(True, "Server", guild.json()["name"]))

        roles = {r["name"]: r for r in (await http.get(f"/guilds/{guild_id}/roles")).json()}
        wanted = [settings.discord_approver_role, *settings.discord_role_traits]
        missing = [r for r in wanted if r not in roles]
        out.append(
            Check(
                not missing,
                "Roles",
                "missing: " + ", ".join(missing) if missing else ", ".join(wanted),
                "Run `@guildgate setup` or create them by hand.",
            )
        )

        member = (await http.get(f"/guilds/{guild_id}/members/{bot['id']}")).json()
        perms = 0
        everyone = roles.get("@everyone", {})
        perms |= int(everyone.get("permissions", 0))
        by_id = {r["id"]: r for r in roles.values()}
        for role_id in member.get("roles", []):
            perms |= int(by_id.get(role_id, {}).get("permissions", 0))
        channels = (await http.get(f"/guilds/{guild_id}/channels")).json()
        audit = next(
            (c for c in channels if str(c["id"]) == str(settings.discord_audit_channel_id)), None
        )
        if audit is None:
            out.append(
                Check(
                    False,
                    "#audit channel",
                    "not found",
                    "Run `@guildgate setup`, then set GUILDGATE_DISCORD_AUDIT_CHANNEL_ID.",
                )
            )
        else:
            # Apply channel overwrites for @everyone and the bot's roles/member.
            allow = deny = 0
            for ow in audit.get("permission_overwrites", []):
                if (
                    ow["id"] == guild_id
                    or str(ow["id"]) == str(guild_id)
                    or ow["id"] in member.get("roles", [])
                    or ow["id"] == bot["id"]
                ):
                    allow |= int(ow["allow"])
                    deny |= int(ow["deny"])
            effective = perms if perms & ADMINISTRATOR else (perms & ~deny) | allow
            lacking = [
                n
                for n, bit in PERMISSIONS.items()
                if not (effective & ADMINISTRATOR or effective & bit)
            ]
            out.append(
                Check(
                    not lacking,
                    "#audit channel",
                    f"#{audit['name']}" + (f" - missing {', '.join(lacking)}" if lacking else ""),
                    "Give the bot those permissions in the channel.",
                )
            )
        manage_roles = bool(perms & ADMINISTRATOR or perms & (1 << 28))
        out.append(
            Check(
                manage_roles,
                "Manage Roles (for `@guildgate setup`)",
                "yes" if manage_roles else "no",
                "Optional: grant Manage Roles so `@guildgate setup` can create roles.",
                warn=True,
            )
        )
    return out


async def run_checks(settings: Settings | None = None) -> list[Check]:
    settings = settings or get_settings()
    flagsmith, discord = await asyncio.gather(check_flagsmith(settings), check_discord(settings))
    return [*flagsmith, *check_model(settings), *discord]


def render(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        mark = "OK  " if c.ok else ("WARN" if c.warn else "FAIL")
        lines.append(f"[{mark}] {c.name}: {c.detail}")
        if not c.ok and c.fix:
            lines.append(f"       fix: {c.fix}")
    failures = sum(1 for c in checks if not c.ok and not c.warn)
    lines.append(
        f"\n{len(checks) - failures}/{len(checks)} checks passed"
        + ("" if not failures else f" - {failures} to fix")
    )
    return "\n".join(lines)


def main() -> None:
    checks = asyncio.run(run_checks())
    print(render(checks))
    raise SystemExit(1 if any(not c.ok and not c.warn for c in checks) else 0)


if __name__ == "__main__":
    main()
