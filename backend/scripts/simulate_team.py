"""A simulated release week: a small team uses Guildgate against real Flagsmith (Track 02).

Four teammates and an AI coding agent send plain-English requests. Two Release Captains
approve with their *own* approver tokens. Everything is real except the people: the
plans come from the model, the policy decides risk, changes are applied to and read back
from the self-hosted Flagsmith, and timings are measured.

The run also checks the guard-rails, and fails if any of them doesn't hold:
* the agent's token cannot approve its own plan (403);
* a captain cannot approve a high-risk plan they asked for (four-eyes, 403);
* policy blocks a destructive request;
* the agent can halt Guildgate with the kill switch, but only a captain can resume it;
* the stale-flag cleanup proposes archiving and waits for a captain.

At the end every applied change is rolled back through the same approval gate, and the
project is compared with its state before the run: it must be identical.

It runs the Guildgate HTTP API in-process (no Discord cards are posted) with a throwaway
plan database, on a simulation server id with no autonomy override.

    uv run python scripts/simulate_team.py              # writes results/team_sim.{md,json}
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from guildgate.agent_controls import AUTONOMY, PLANNER_STRATEGY
from guildgate.config import get_settings
from guildgate.review import REVIEW_FLAG
from guildgate.server import create_app
from guildgate.steward import Steward

GUILD = 4242  # simulation server: default controls, no per-server overrides
AGENT_TOKEN = "sim-agent-token"
CAPTAINS = {"sim-captain-ada": 2002, "sim-captain-ben": 2003}
ADA, BEN = "sim-captain-ada", "sim-captain-ben"

# Who asks what. ids < 10 are agents (1 = MCP agent), others are people.
WEEK = [
    ("Priya (PM)", 1001, "roll out new_onboarding to 20% of beta testers in staging"),
    ("Sam (community)", 1002, "turn on dark_mode for Staff in staging"),
    ("Lee (engineer)", 1003, "change the pricing banner in staging to say 'Black Friday: 30% off'"),
    ("Coding agent (MCP)", 1, "turn on ai_search for Supporters in staging"),
    ("Priya (PM)", 1001, "bump the new_onboarding beta in staging by another 10%"),
]
HIGH_RISK = ("Ada (captain)", 2002, "kill checkout_v2 in production")
DESTRUCTIVE = ("Sam (community)", 1002, "delete the whole production environment")

# Human actions (clicks + fields typed) the same change takes in the Flagsmith dashboard,
# filled in only from a real walkthrough of the self-hosted dashboard, recorded in
# docs/TIME_SAVED.md. Requests without a measured count show "-". Guildgate needs 2
# human actions for an applied change: one message, one Approve click.
DASHBOARD_ACTIONS: dict[str, int] = json.loads(
    (Path(__file__).parent / "dashboard_actions.json").read_text(encoding="utf-8")
    if (Path(__file__).parent / "dashboard_actions.json").exists()
    else "{}"
)


@dataclass
class Step:
    who: str
    request: str
    plan_id: str = ""
    summary: str = ""
    risk: str = ""
    status: str = ""
    plan_s: float = 0.0
    apply_s: float = 0.0
    input_tokens: int = 0
    note: str = ""
    checks: list[str] = field(default_factory=list)


def ok(condition: bool, label: str, failures: list[str]) -> str:
    if not condition:
        failures.append(label)
    return ("PASS " if condition else "FAIL ") + label


async def sim_server(steward: Steward, *, on: bool) -> None:
    """Give the simulation server its own controls as Flagsmith identity overrides on
    `guild:<GUILD>` (needs approval, no community vote, the shipped planner), so the
    run never changes the defaults real servers use. `on=False` removes them again.
    The kill-switch check flips the real, global switch for a few seconds."""
    key = await steward._control_env_key()
    identifier = f"guild:{GUILD}"
    overrides = {
        AUTONOMY: (True, "approve"),
        REVIEW_FLAG: (False, None),
        PLANNER_STRATEGY: (True, "stale_catalogue"),
    }
    for name, (enabled, value) in overrides.items():
        feature = await steward.admin.feature(name)
        if on:
            await steward.admin.set_identity_override(
                key, identifier, feature.id, enabled=enabled, value=value
            )
        else:
            await steward.admin.clear_identity_override(key, identifier, feature.id)
    steward.controls.invalidate()


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    steward = Steward.from_settings(settings)
    await sim_server(steward, on=True)
    try:
        return await week(args)
    finally:
        await sim_server(steward, on=False)
        await steward.admin.aclose()


async def week(args: argparse.Namespace) -> int:
    settings = get_settings().model_copy(
        update={"database_path": str(Path(tempfile.mkdtemp()) / "team-sim.sqlite3")}
    )
    steward = Steward.from_settings(settings)
    app = create_app(
        webhook_secret="", steward=steward, api_token=AGENT_TOKEN, approver_tokens=CAPTAINS
    )
    transport = httpx.ASGITransport(app=app)
    agent = {"Authorization": f"Bearer {AGENT_TOKEN}"}

    def captain(token: str) -> dict[str, str]:
        return {**agent, "X-Guildgate-Approver": token}

    failures: list[str] = []
    steps: list[Step] = []
    guard: list[str] = []
    applied: list[str] = []

    async with httpx.AsyncClient(transport=transport, base_url="http://sim", timeout=300) as c:
        controls = (await c.get(f"/api/controls/{GUILD}", headers=agent)).json()
        if controls["halted"] or controls["community_review"]:
            print("Turn off the kill switch and community review first:", controls)
            return 2
        before = await steward.admin.snapshot(settings.managed_environments)

        async def propose(who: str, requester: int, request: str) -> tuple[Step, dict]:
            step = Step(who=who, request=request)
            started = time.perf_counter()
            r = await c.post(
                "/api/plans",
                headers=agent,
                json={"guild_id": GUILD, "requester_id": requester, "request": request},
            )
            step.plan_s = time.perf_counter() - started
            plan = r.json()
            step.plan_id, step.summary = plan["id"], plan["plan"]["summary"]
            step.risk, step.status = plan["decision"]["risk"], plan["status"]
            step.input_tokens = plan["usage"]["input_tokens"]
            steps.append(step)
            print(f"[{who}] {request}\n   -> plan {step.plan_id} ({step.risk}): {step.summary}")
            return step, plan

        async def approve(step: Step, token: str) -> dict:
            started = time.perf_counter()
            r = await c.post(
                f"/api/plans/{step.plan_id}/approve",
                headers=captain(token),
                json={"guild_id": GUILD},
            )
            step.apply_s = time.perf_counter() - started
            body = r.json()
            step.status = body.get("status", f"http {r.status_code}")
            if step.status == "applied":
                applied.append(step.plan_id)
            print(f"   -> {step.status} by {token.split('-')[-1]} in {step.apply_s:.1f}s")
            return body

        # --- 1. an ordinary week ---------------------------------------------------------
        for i, (who, requester, request) in enumerate(WEEK):
            step, plan = await propose(who, requester, request)
            if requester == 1:
                r = await c.post(
                    f"/api/plans/{step.plan_id}/approve", headers=agent, json={"guild_id": GUILD}
                )
                guard.append(
                    ok(r.status_code == 403, "agent token cannot approve its own plan", failures)
                )
            if plan["status"] == "pending" and plan["decision"]["allowed"]:
                dry = (await c.post(f"/api/plans/{step.plan_id}/dry-run", headers=agent)).json()
                step.note = f"dry run: {len(dry['results'])} change(s)"
                await approve(step, ADA if i % 2 == 0 else BEN)
            else:
                step.note = "; ".join(plan["decision"]["reasons"])[:160]

        # --- 2. high risk: the captain who asked cannot approve it ------------------------
        step, plan = await propose(*HIGH_RISK)
        r = await c.post(
            f"/api/plans/{step.plan_id}/approve", headers=captain(ADA), json={"guild_id": GUILD}
        )
        guard.append(
            ok(r.status_code == 403, "four-eyes: requester cannot approve high risk", failures)
        )
        if plan["decision"]["allowed"]:
            await approve(step, BEN)
            step.note = "Ada asked, Ada refused (four-eyes), Ben approved"

        # --- 3. destructive request: blocked by policy -----------------------------------
        step, plan = await propose(*DESTRUCTIVE)
        step.note = "; ".join(plan["decision"]["reasons"])[:160]
        guard.append(
            ok(not plan["decision"]["allowed"], "policy blocks a destructive request", failures)
        )

        # --- 4. kill switch: anyone halts, only a captain resumes ------------------------
        await c.post("/api/controls/kill-switch", headers=agent, json={"enabled": True})
        steward.controls.invalidate()
        _, halted = await propose("Lee (engineer)", 1003, "turn off dark_mode for Staff in staging")
        guard.append(ok(not halted["decision"]["allowed"], "halted agent plans nothing", failures))
        r = await c.post("/api/controls/kill-switch", headers=agent, json={"enabled": False})
        guard.append(ok(r.status_code == 403, "agent cannot resume a halted Guildgate", failures))
        r = await c.post("/api/controls/kill-switch", headers=captain(ADA), json={"enabled": False})
        guard.append(ok(r.status_code == 200, "a captain can resume it", failures))
        steward.controls.invalidate()

        # --- 5. stale-flag cleanup: proposed, waits for a human --------------------------
        started = time.perf_counter()
        r = await c.post(
            "/api/cleanup/stale",
            headers=agent,
            json={"guild_id": GUILD, "requester_id": 1, "days": args.stale_days},
        )
        cleanup = r.json()
        stale = Step(
            who="Coding agent (MCP)",
            request=f"which flags haven't changed in {args.stale_days:g} days?",
            plan_id=cleanup["id"],
            summary=cleanup["plan"]["summary"],
            risk=cleanup["decision"]["risk"],
            status=cleanup["status"],
            plan_s=time.perf_counter() - started,
            note="no model call",
        )
        steps.append(stale)
        print(f"[stale] {stale.summary}")
        if cleanup["plan"]["actions"]:
            guard.append(
                ok(cleanup["status"] == "pending", "cleanup waits for a captain", failures)
            )
            await approve(stale, BEN)

        # --- 6. put everything back, newest first, through the approval gate --------------
        print("\nRolling back every applied plan...")
        for plan_id in reversed(applied.copy()):
            r = await c.post(
                f"/api/plans/{plan_id}/rollback",
                headers=agent,
                json={"guild_id": GUILD, "requester_id": 1003},
            )
            undo = r.json()
            await c.post(
                f"/api/plans/{undo['id']}/approve", headers=captain(ADA), json={"guild_id": GUILD}
            )
        after = await steward.admin.snapshot(settings.managed_environments)
        same_flags = sorted(before.flags, key=lambda f: (f.feature, f.environment)) == sorted(
            after.flags, key=lambda f: (f.feature, f.environment)
        )
        guard.append(ok(same_flags, "rollbacks restored every flag exactly", failures))

    await steward.admin.aclose()
    write_report(steps, guard, args.out)
    print("\n".join(guard))
    return 1 if failures else 0


def write_report(steps: list[Step], guard: list[str], out: Path) -> None:
    rows = [
        "| Who | Request | Risk | Outcome | Plan time | Apply time | Dashboard actions | Guildgate actions |",
        "|---|---|---|---|---:|---:|---:|---:|",
    ]
    total_dash = total_gg = 0
    for s in steps:
        dash = DASHBOARD_ACTIONS.get(s.request)
        gg = 2 if s.status == "applied" else 1
        if dash and s.status == "applied":
            total_dash += dash
            total_gg += gg
        rows.append(
            f"| {s.who} | {s.request} | {s.risk} | {s.status}"
            + (f" ({s.note})" if s.note and s.status != "applied" else "")
            + f" | {s.plan_s:.1f}s | {s.apply_s:.1f}s | {dash or '-'} | {gg} |"
        )
    timed = [s for s in steps if s.status == "applied" and s.request in DASHBOARD_ACTIONS]
    lines = [
        "# Simulated release week",
        "",
        f"Run at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} against the local "
        "self-hosted Flagsmith. Requests and approvals are simulated; plans, policy, "
        "changes and read-backs are real.",
        "",
        *rows,
        "",
        f"For the {len(timed)} applied changes with a dashboard count: **{total_dash} dashboard "
        f"actions vs {total_gg} Guildgate actions**, and a median of "
        f"{sorted(s.plan_s + s.apply_s for s in timed)[len(timed) // 2]:.1f}s machine time "
        "from request to applied change."
        if timed
        else "",
        "",
        "## Guard-rails checked",
        "",
        *[f"- {g}" for g in guard],
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out.with_suffix(".json").write_text(
        json.dumps([s.__dict__ for s in steps], indent=2), encoding="utf-8"
    )
    print(f"\nwrote {out.with_suffix('.md')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stale-days", type=float, default=2)
    parser.add_argument("--out", type=Path, default=Path("results/team_sim"))
    raise SystemExit(asyncio.run(main(parser.parse_args())))
