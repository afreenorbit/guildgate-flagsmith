"""HTTP side of Guildgate.

Public:
* ``GET /`` and ``/static/*`` - the Guildgate console (a single-page app; it asks for the
  API token and keeps it in the browser).
* ``GET /demo/{discord_user_id}`` - "Questboard", a demo product whose features are driven
  by the member's Discord roles via Flagsmith. ``/demo/{id}/flags`` is its JSON.
* ``POST /webhooks/flagsmith`` - Flagsmith environment webhooks, verified with the
  ``X-Flagsmith-Signature`` HMAC. Stored in the change log and posted to Discord #audit.
* ``GET /healthz``.

Behind ``Authorization: Bearer <GUILDGATE_API_TOKEN>`` (``/api/...``): the same Steward
flow as the Discord bot, plus operator controls, the change log, the experiment and
member role simulation.

The API token is the *agent* credential: the MCP server and simulations hold it. It can
propose, dry-run, read and halt, but it can never approve. Decisions (approve, reject,
revise, resume after a halt, autonomy changes) also need ``X-Guildgate-Approver: <token>``,
one of ``GUILDGATE_APPROVER_TOKENS``. The approver's identity comes from that token, never
from the request body, so nobody can approve "as" someone else. With no approver tokens
configured, decisions can only be made in Discord, where the bot checks the approver role.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from guildgate.agent_controls import Autonomy
from guildgate.changelog import AuditQuery, Change, ChangeLog, parse_audit_query, summarise
from guildgate.flagsmith_admin import FlagsmithError
from guildgate.review import Vote
from guildgate.rolesync import traits_for
from guildgate.steward import is_promotable

if TYPE_CHECKING:
    from guildgate.bot.client import GuildgateBot
    from guildgate.quest import QuestExperiment
    from guildgate.rolesync import ProductFlags
    from guildgate.steward import Steward

log = logging.getLogger("guildgate.server")
WEB = Path(__file__).parent / "web"


class PlanRequest(BaseModel):
    guild_id: int
    requester_id: int
    request: str


class Decision(BaseModel):
    guild_id: int
    # Ignored: the approver is whoever holds the X-Guildgate-Approver token. Kept so older
    # clients that still send it are not rejected.
    approver_id: int | None = None


class KillSwitch(BaseModel):
    enabled: bool


class AutonomyRequest(BaseModel):
    autonomy: Autonomy | None  # None removes the per-server override


class RolesRequest(BaseModel):
    roles: list[str]


class Question(BaseModel):
    question: str


class RollbackRequest(BaseModel):
    guild_id: int
    requester_id: int


class StaleRequest(BaseModel):
    guild_id: int
    requester_id: int
    days: float = 30


class VoteRequest(BaseModel):
    voter_id: int
    vote: Vote
    comment: str | None = None


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    if not secret:
        return True  # signing not configured; acceptable for local demos only
    if not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _state_line(state: dict[str, Any] | None) -> str:
    if not state:
        return "(none)"
    on = "ON" if state.get("enabled") else "OFF"
    value = state.get("feature_state_value")
    return on + (f", value `{value}`" if value not in (None, "") else "")


def _scope(state: dict[str, Any] | None) -> str:
    state = state or {}
    if state.get("feature_segment"):
        return f"segment {state['feature_segment'].get('segment', {}).get('name', '?')}"
    if state.get("identity_identifier"):
        return f"identity {state['identity_identifier']}"
    return ""


def describe_webhook(payload: dict[str, Any]) -> dict[str, str] | None:
    """Turn a Flagsmith FLAG_UPDATED webhook into a before/after summary."""
    if payload.get("event_type") != "FLAG_UPDATED":
        return None
    data = payload.get("data", {})
    new = data.get("new_state") or {}
    previous = data.get("previous_state") or {}
    feature = (new.get("feature") or previous.get("feature") or {}).get("name", "?")
    environment = (new.get("environment") or previous.get("environment") or {}).get("name", "?")
    scope = _scope(new) or _scope(previous)
    return {
        "title": f"`{feature}` changed in {environment}" + (f" ({scope})" if scope else ""),
        "feature": feature,
        "environment": environment,
        "scope": scope,
        "before": _state_line(data.get("previous_state")),
        "after": _state_line(data.get("new_state")),
        "by": str(data.get("changed_by") or "unknown"),
    }


def _plan_json(stored: Any, promote_from: str = "staging") -> dict[str, Any]:
    promotable = is_promotable(stored, promote_from)
    return {
        "id": stored.id,
        "guild_id": str(stored.guild_id),
        "requester_id": str(stored.requester_id),
        "status": stored.status,
        "decided_by": str(stored.decided_by) if stored.decided_by is not None else None,
        "request": stored.request,
        "created_at": stored.created_at,
        "plan": stored.plan.model_dump(),
        "decision": stored.decision.model_dump(),
        "receipt": stored.receipt.model_dump() if stored.receipt else None,
        "promotable": promotable,
    }


def _controls_json(c: Any) -> dict[str, Any]:
    return {
        "halted": c.halted,
        "autonomy": c.autonomy,
        "allowed_actions": sorted(c.allowed_actions),
        "planner_strategy": c.planner_strategy,
        "community_review": (
            {"quorum": c.review.quorum, "approve_share": c.review.approve_share}
            if getattr(c, "review", None)
            else None
        ),
    }


APPROVER_HEADER = "X-Guildgate-Approver"


def approver_dependency(approver_tokens: dict[str, int]) -> Callable[..., int]:
    """Resolve the X-Guildgate-Approver token to the approver's Discord user id."""

    def approver(x_guildgate_approver: str = Header(default="")) -> int:
        for token, user_id in approver_tokens.items():
            if token and x_guildgate_approver and hmac.compare_digest(token, x_guildgate_approver):
                return user_id
        raise HTTPException(
            status_code=403,
            detail=(
                "Decisions need a human approver: send an X-Guildgate-Approver token, or "
                "approve in Discord, where Guildgate checks the approver role. The agent "
                "token can propose but never approve."
            ),
        )

    return approver


def steward_router(
    steward: Steward,
    api_token: str,
    *,
    approver_tokens: dict[str, int] | None = None,
    changelog: ChangeLog | None = None,
    product_flags: ProductFlags | None = None,
    quest: QuestExperiment | None = None,
    on_vote: Callable[[str], None] | None = None,
    on_new_plan: Callable[[str], None] | None = None,
) -> APIRouter:
    """`on_vote` refreshes a plan's Discord card; `on_new_plan` posts a card for a plan
    created over HTTP (console, MCP agents, simulations), so people see it in Discord."""

    def authorise(authorization: str = Header(default="")) -> None:
        if not hmac.compare_digest(authorization, f"Bearer {api_token}"):
            raise HTTPException(status_code=401, detail="missing or wrong bearer token")

    approver_tokens = {t: uid for t, uid in (approver_tokens or {}).items() if t != api_token}
    approver = approver_dependency(approver_tokens)

    router = APIRouter(prefix="/api", dependencies=[Depends(authorise)])

    def dump(plan_id: str) -> dict[str, Any]:
        stored = steward.store.get(plan_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="unknown plan")
        return _plan_json(stored, steward.settings.promote_from)

    def changed(plan_id: str) -> None:
        """A plan changed over HTTP (console, simulation): refresh its Discord card."""
        if on_vote is not None:
            on_vote(plan_id)

    def created(plan_id: str) -> None:
        if on_new_plan is not None:
            on_new_plan(plan_id)

    # --- agent controls -------------------------------------------------------------------

    @router.get("/controls/{guild_id}")
    async def controls(guild_id: int) -> dict[str, Any]:
        return _controls_json(await steward.controls.for_guild(guild_id))

    @router.post("/controls/kill-switch")
    async def kill_switch(
        body: KillSwitch, x_guildgate_approver: str = Header(default="")
    ) -> dict[str, Any]:
        # Anyone holding the API token may halt the agent. Only an approver may resume it.
        if not body.enabled:
            approver(x_guildgate_approver)
        await steward.set_kill_switch(body.enabled)
        return {"halted": body.enabled}

    @router.get("/servers")
    async def servers() -> list[dict[str, Any]]:
        return await steward.guild_overrides()

    @router.post("/servers/{guild_id}/autonomy")
    async def server_autonomy(
        guild_id: int, body: AutonomyRequest, _approver: int = Depends(approver)
    ) -> dict[str, Any]:
        await steward.set_guild_autonomy(guild_id, body.autonomy)
        return _controls_json(await steward.controls.for_guild(guild_id))

    # --- plans ------------------------------------------------------------------------------

    @router.get("/plans")
    async def list_plans(limit: int = 50) -> list[dict[str, Any]]:
        return [_plan_json(p, steward.settings.promote_from) for p in steward.store.list(limit)]

    @router.post("/plans")
    async def propose(body: PlanRequest) -> dict[str, Any]:
        proposal = await steward.propose(
            guild_id=body.guild_id, requester_id=body.requester_id, request=body.request
        )
        created(proposal.stored.id)
        return {
            **dump(proposal.stored.id),
            "auto_applied": proposal.auto_applied,
            "strategy": proposal.result.strategy,
            "controls": _controls_json(proposal.controls),
            "usage": {
                "input_tokens": proposal.result.input_tokens,
                "output_tokens": proposal.result.output_tokens,
                "latency_ms": proposal.result.latency_ms,
            },
        }

    @router.get("/plans/{plan_id}")
    async def get_plan(plan_id: str) -> dict[str, Any]:
        return dump(plan_id)

    @router.post("/plans/{plan_id}/dry-run")
    async def dry_run(plan_id: str) -> dict[str, Any]:
        try:
            return (await steward.preview(plan_id)).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc

    @router.post("/plans/{plan_id}/approve")
    async def approve(
        plan_id: str, body: Decision, approver_id: int = Depends(approver)
    ) -> dict[str, Any]:
        stored = steward.store.get(plan_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="unknown plan")
        if stored.decision.risk == "high" and approver_id == stored.requester_id:
            raise HTTPException(status_code=403, detail="high-risk plans need a second person")
        try:
            await steward.approve(plan_id, approver_id, body.guild_id)
        except PermissionError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        changed(plan_id)
        return dump(plan_id)

    # --- community review -------------------------------------------------------------------

    @router.get("/plans/{plan_id}/review")
    async def get_review(plan_id: str) -> dict[str, Any]:
        try:
            return (await steward.review(plan_id)).as_dict()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc

    @router.post("/plans/{plan_id}/votes")
    async def vote(plan_id: str, body: VoteRequest) -> dict[str, Any]:
        try:
            review = await steward.vote(
                plan_id, voter_id=body.voter_id, vote=body.vote, comment=body.comment
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        changed(plan_id)
        return review.as_dict()

    @router.post("/plans/{plan_id}/revise")
    async def revise(
        plan_id: str, body: Decision, approver_id: int = Depends(approver)
    ) -> dict[str, Any]:
        try:
            proposal = await steward.revise(
                plan_id, guild_id=body.guild_id, approver_id=approver_id
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        changed(plan_id)
        created(proposal.stored.id)
        return {**dump(proposal.stored.id), "revised_from": plan_id}

    @router.post("/plans/{plan_id}/reject")
    async def reject(
        plan_id: str, body: Decision, approver_id: int = Depends(approver)
    ) -> dict[str, Any]:
        if not steward.reject(plan_id, approver_id):
            raise HTTPException(status_code=409, detail="This plan is no longer pending.")
        changed(plan_id)
        return dump(plan_id)

    # --- change log ---------------------------------------------------------------------------

    @router.get("/changes")
    async def changes(environment: str | None = None, hours: int = 24) -> list[dict[str, Any]]:
        if changelog is None:
            return []
        since = datetime.now(UTC) - timedelta(hours=hours)
        return [c.__dict__ for c in changelog.since(since, environment, limit=200)]

    @router.post("/changes/ask")
    async def ask_changes(body: Question) -> dict[str, Any]:
        query = parse_audit_query(body.question) or AuditQuery(
            None,
            datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0),
            "today (UTC)",
        )
        found = changelog.since(query.since, query.environment) if changelog else []
        return {"answer": summarise(found, query), "count": len(found)}

    # --- experiment -------------------------------------------------------------------------------

    @router.get("/experiment")
    async def experiment(preset: str = "agent") -> dict[str, Any]:
        from guildgate.experiment_setup import PRESETS, ExperimentSetup

        if preset not in PRESETS:
            raise HTTPException(status_code=404, detail="unknown experiment")
        setup = ExperimentSetup(steward.admin, spec=PRESETS[preset])
        try:
            status = await setup.status()
        except SystemExit as exc:  # no open experiment
            status = {"experiment": None, "detail": str(exc)}
        if preset == "member" and quest is not None:
            # Guildgate's own per-member count (excluded accounts left out), as a cross-check.
            status["local"] = quest.progress.summary()
        return status

    @router.post("/experiment/refresh")
    async def experiment_refresh(preset: str = "agent") -> dict[str, Any]:
        from guildgate.experiment_setup import PRESETS, ExperimentSetup

        try:
            await ExperimentSetup(steward.admin, spec=PRESETS[preset]).refresh()
        except FlagsmithError as exc:
            raise HTTPException(status_code=429, detail=str(exc)[:200]) from exc
        return {"refreshing": True}

    # --- rollback + doctor -----------------------------------------------------------------------

    @router.post("/plans/{plan_id}/rollback")
    async def rollback(plan_id: str, body: RollbackRequest) -> dict[str, Any]:
        try:
            proposal = await steward.rollback(
                plan_id, guild_id=body.guild_id, requester_id=body.requester_id
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return dump(proposal.stored.id)

    @router.post("/plans/{plan_id}/promote")
    async def promote(plan_id: str, body: RollbackRequest) -> dict[str, Any]:
        try:
            proposal = await steward.promote(
                plan_id, guild_id=body.guild_id, requester_id=body.requester_id
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown plan") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return dump(proposal.stored.id)

    @router.post("/cleanup/stale")
    async def stale_cleanup(body: StaleRequest) -> dict[str, Any]:
        """Propose archiving stale flags. Like every plan, it waits for a human approval."""
        from datetime import timedelta

        proposal = await steward.stale_cleanup(
            guild_id=body.guild_id,
            requester_id=body.requester_id,
            window=timedelta(days=body.days),
        )
        created(proposal.stored.id)
        return dump(proposal.stored.id)

    @router.get("/doctor")
    async def doctor() -> list[dict[str, Any]]:
        from guildgate.doctor import run_checks

        return [c.__dict__ for c in await run_checks(steward.settings)]

    # --- members (role sync without Discord) ------------------------------------------------------

    @router.post("/members/{member_id}/roles")
    async def member_roles(member_id: int, body: RolesRequest) -> dict[str, Any]:
        if product_flags is None:
            raise HTTPException(status_code=503, detail="product environment not configured")
        traits = traits_for(set(body.roles), steward.settings.discord_role_traits)
        await product_flags.sync_member(member_id, traits)
        return {"traits": traits, "flags": await product_flags.flags_for(member_id)}

    return router


def render_demo(member_id: int, flags: dict[str, dict[str, Any]]) -> str:
    template = (WEB / "demo.html").read_text(encoding="utf-8")
    data = json.dumps({"member": str(member_id), "flags": flags}).replace("</", "<\\/")
    return template.replace("__GUILDGATE_DATA__", data)


def create_app(
    *,
    webhook_secret: str,
    bot: GuildgateBot | None = None,
    product_flags: ProductFlags | None = None,
    steward: Steward | None = None,
    api_token: str = "",
    approver_tokens: dict[str, int] | None = None,
    changelog: ChangeLog | None = None,
    quest: QuestExperiment | None = None,
    audit_ignore_prefixes: list[str] | None = None,
) -> FastAPI:
    audit_ignore_prefixes = (
        audit_ignore_prefixes if audit_ignore_prefixes is not None else ["live_"]
    )
    app = FastAPI(title="Guildgate")
    recent_webhooks: list[dict[str, str]] = []
    if steward is not None and api_token:
        app.include_router(
            steward_router(
                steward,
                api_token,
                approver_tokens=approver_tokens,
                changelog=changelog,
                product_flags=product_flags,
                quest=quest,
                on_vote=bot.schedule_card_refresh if bot is not None else None,
                on_new_plan=bot.schedule_new_card if bot is not None else None,
            )
        )
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    # Cache-bust the console's assets on every restart, so a redeploy is picked up at once.
    version = str(int(max((WEB / n).stat().st_mtime for n in ("app.js", "style.css"))))

    @app.get("/", include_in_schema=False, response_class=HTMLResponse)
    async def console() -> str:
        page = (WEB / "index.html").read_text(encoding="utf-8")
        return page.replace("/static/app.js", f"/static/app.js?v={version}").replace(
            "/static/style.css", f"/static/style.css?v={version}"
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        planner = getattr(steward, "planner", None)
        provider = getattr(planner, "label", None)
        settings = getattr(steward, "settings", None)
        key = (
            getattr(settings, "groq_api_key", "")
            if provider and provider.startswith("groq/")
            else getattr(settings, "anthropic_api_key", "")
        )
        return {
            "status": "ok",
            "discord": bool(bot and bot.is_ready()),
            "api": steward is not None and bool(api_token),
            "console_approvals": bool(approver_tokens),
            "role_sync": product_flags is not None,
            "provider": provider if key else None,
        }

    @app.get("/webhooks/recent")
    async def webhooks_recent() -> list[dict[str, str]]:
        return list(reversed(recent_webhooks))

    @app.post("/webhooks/flagsmith")
    async def flagsmith_webhook(request: Request) -> dict[str, bool]:
        body = await request.body()
        if not verify_signature(body, request.headers.get("X-Flagsmith-Signature"), webhook_secret):
            raise HTTPException(status_code=401, detail="bad signature")
        summary = describe_webhook(json.loads(body or b"{}"))
        if summary and summary["feature"].startswith(tuple(audit_ignore_prefixes)):
            return {"ok": True}  # automated test flags: keep them out of the log and #audit
        if summary:
            log.info(
                "flagsmith webhook: %s | %s -> %s",
                summary["title"],
                summary["before"],
                summary["after"],
            )
            recent_webhooks.append(summary)
            del recent_webhooks[:-50]
            if changelog is not None:
                changelog.record(
                    Change(
                        at=datetime.now(UTC).isoformat(),
                        environment=summary["environment"],
                        feature=summary["feature"],
                        scope=summary["scope"],
                        before=summary["before"],
                        after=summary["after"],
                        changed_by=summary["by"],
                    )
                )
        if summary and bot is not None:
            import discord

            embed = discord.Embed(title=summary["title"][:256], colour=discord.Colour.blurple())
            embed.add_field(name="Before", value=summary["before"])
            embed.add_field(name="After", value=summary["after"])
            embed.set_footer(text=f"Changed by {summary['by']} (Flagsmith webhook)")
            await bot.audit(embed)
        return {"ok": True}

    @app.get("/demo/{discord_user_id}/flags")
    async def demo_flags(discord_user_id: int) -> dict[str, Any]:
        if product_flags is None:
            raise HTTPException(status_code=503, detail="product environment not configured")
        return await product_flags.flags_for(discord_user_id)

    @app.get("/demo/{discord_user_id}", response_class=HTMLResponse)
    async def demo(discord_user_id: int) -> str:
        if product_flags is None:
            raise HTTPException(status_code=503, detail="product environment not configured")
        return render_demo(discord_user_id, await product_flags.flags_for(discord_user_id))

    return app
