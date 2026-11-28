"""Simulate a community review with hundreds of members, against a *running* Guildgate.

The whole workflow, through the same HTTP API the console uses, on real self-hosted
Flagsmith:

    1. a plan is proposed (here, or by someone in Discord: pass --plan-id)
    2. round 1: N members vote; most ask for a change and say what to change
    3. the captain tries to approve -> refused, the community hasn't agreed
    4. the captain has the AI revise the plan from the feedback
    5. round 2: members vote on the revised plan; most say it looks good
    6. the captain approves -> applied to Flagsmith -> read back from Flagsmith

The captain's steps run over the API (--captain api, the default) or are left to a human
Release Captain clicking the buttons in Discord (--captain discord): the script then waits
for the click. Simulated voters have ids from 9_000_000_000 up, so they can't clash with
real Discord members. Voting behaviour is an assumption stated up front (--round1-good,
--round2-good); the point is that the pipeline and the rule work, not who'd vote how.

    uv run python scripts/simulate_review.py --enable-review --quorum 300
    uv run python scripts/simulate_review.py --voters 400
    uv run python scripts/simulate_review.py --plan-id ab12cd34 --captain discord
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time

import httpx

from guildgate.config import get_settings
from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.review import REVIEW_FLAG

FIRST_VOTER = 9_000_000_000
REQUEST = "roll out new_onboarding to 30% of beta testers in staging"
# What members who want a change say. Weighted: most agree on a smaller first step.
NOTES = [
    ("Start smaller: 10% of beta testers first, not 30%", 6),
    ("start smaller, 10% of beta testers first not 30%", 2),
    ("Too big a jump for the first day", 2),
    ("Can we wait until the onboarding bug is fixed?", 1),
    ("", 2),  # some people don't leave a note
]


def say(text: str) -> None:
    print(text, flush=True)


def tally_line(r: dict) -> str:
    return (
        f"{r['looks_good']} looks good / {r['change_required']} change required "
        f"({r['looks_good_share']:.0%}, quorum {r['total']}/{r['quorum']}, "
        f"needs {r['approve_share']:.0%}) -> {r['verdict'].upper()}"
    )


async def enable_review(quorum: int, share: float) -> None:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        feature = await admin.feature(REVIEW_FLAG)
        key = (await admin.environment("guildgate-control")).api_key
        value = f'{{"quorum": {quorum}, "approve_share": {share}}}'
        await admin.patch_flag(
            key,
            feature.id,
            {"environment_default": {"enabled": True, "value": {"type": "string", "value": value}}},
        )
        say(f"[flagsmith] {REVIEW_FLAG} ON in guildgate-control, value {value}")
    finally:
        await admin.aclose()


async def flag_state(feature: str, environment: str) -> str:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        snapshot = await admin.snapshot([environment])
    finally:
        await admin.aclose()
    for flag in snapshot.flags:
        if flag.feature == feature and flag.environment == environment:
            overrides = ", ".join(
                f"{o.get('segment')}: {'ON' if o.get('enabled') else 'OFF'}"
                + (f" {o['percentage']}%" if o.get("percentage") is not None else "")
                for o in flag.segment_overrides
            )
            return f"default {'ON' if flag.enabled else 'OFF'}; overrides: {overrides or 'none'}"
    return "(flag not found)"


class Api:
    def __init__(self, base: str, token: str, guild_id: int, approver_token: str = "") -> None:
        headers = {"Authorization": f"Bearer {token}"}
        if approver_token:
            # The captain's own credential; the agent token alone can never approve.
            headers["X-Guildgate-Approver"] = approver_token
        self.client = httpx.AsyncClient(base_url=base, headers=headers, timeout=180)
        self.guild_id = guild_id

    async def call(self, method: str, path: str, **kw) -> httpx.Response:
        return await self.client.request(method, path, **kw)

    async def vote_round(self, plan_id: str, voters: int, good_share: float, rng) -> dict:
        """Every simulated member votes once, 25 at a time, like a busy server."""
        notes, weights = zip(*NOTES, strict=True)
        sem = asyncio.Semaphore(25)
        failures = 0

        async def one(i: int) -> None:
            nonlocal failures
            good = rng.random() < good_share
            body = {
                "voter_id": FIRST_VOTER + i,
                "vote": "looks_good" if good else "change_required",
                "comment": None if good else rng.choices(notes, weights)[0] or None,
            }
            async with sem:
                r = await self.call("POST", f"/api/plans/{plan_id}/votes", json=body)
            if r.status_code != 200:
                failures += 1

        started = time.perf_counter()
        await asyncio.gather(*(one(i) for i in range(voters)))
        took = time.perf_counter() - started
        review = (await self.call("GET", f"/api/plans/{plan_id}/review")).json()
        say(f"  {voters} votes in {took:.1f}s ({failures} failed)")
        say(f"  tally: {tally_line(review)}")
        for item in review["feedback"]:
            say(f'    - "{item["text"]}" x{item["votes"]}')
        return review

    async def wait_for(self, check, what: str, timeout: float = 900) -> dict:
        say(f"  waiting for a Release Captain in Discord to {what} ...")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = await check()
            if found:
                return found
            await asyncio.sleep(3)
        raise SystemExit(f"timed out waiting to {what}")


def show_plan(plan: dict) -> None:
    say(f"  plan {plan['id']} [{plan['status']}, risk {plan['decision']['risk']}]")
    say(f"  summary: {plan['plan']['summary']}")
    for action in plan["plan"]["actions"]:
        pct = f" {action['percentage']}%" if action.get("percentage") is not None else ""
        say(
            f"    - {action['type']} {action.get('feature') or ''} "
            f"{action.get('segment') or ''}{pct} in {action.get('environment')}"
        )


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    rng = random.Random(args.seed)
    if args.enable_review:
        await enable_review(args.quorum, args.approve_share)
        await asyncio.sleep(4)  # Guildgate caches controls for 3 s
    approver_token = next(iter(settings.approver_tokens), "") if args.captain == "api" else ""
    if args.captain == "api" and not approver_token:
        say("Set GUILDGATE_APPROVER_TOKENS, or use --captain discord and approve in Discord.")
        return 2
    api = Api(args.guildgate, settings.api_token, args.guild_id, approver_token)
    captain = {"guild_id": args.guild_id}

    say("\n== 1. Plan ==")
    if args.plan_id:
        plan = (await api.call("GET", f"/api/plans/{args.plan_id}")).json()
    else:
        r = await api.call(
            "POST",
            "/api/plans",
            json={
                "guild_id": args.guild_id,
                "requester_id": args.requester_id,
                "request": args.request,
            },
        )
        r.raise_for_status()
        plan = r.json()
        say(f"  request: {args.request!r} ({plan['usage']['latency_ms']} ms, {plan['strategy']})")
    show_plan(plan)
    if plan["status"] != "pending":
        say("  the plan isn't pending (blocked or already decided); nothing to vote on")
        return 1

    say(f"\n== 2. Round 1: {args.voters} members vote ==")
    review = await api.vote_round(plan["id"], args.voters, args.round1_good, rng)

    if review["verdict"] == "looks_good":
        # The community agreed first time: the captain's approval is all that's left.
        say("\n== 3. Community agreed: captain approves ==")
        if args.captain == "api":
            r = await api.call("POST", f"/api/plans/{plan['id']}/approve", json=captain)
            applied = r.json()
        else:

            async def approved():
                p = (await api.call("GET", f"/api/plans/{plan['id']}")).json()
                return p if p["status"] in ("applied", "failed", "rejected") else None

            applied = await api.wait_for(approved, "press Approve (or Reject)")
        say(f"  status: {applied.get('status', applied)}")
        await api.client.aclose()
        return 0 if applied.get("status") in ("applied", "rejected") else 1
    if review["verdict"] != "changes_requested":
        say("  quorum not reached; add --voters")
        return 1

    # Safe to try: the server refuses it, which is what this step shows.
    say("\n== 3. Captain tries to approve anyway ==")
    r = await api.call("POST", f"/api/plans/{plan['id']}/approve", json=captain)
    say(f"  HTTP {r.status_code}: {r.json().get('detail', r.json().get('status'))}")
    if r.status_code == 200:
        say("  approval went through without community support: that's a bug")
        return 1

    say("\n== 4. Captain has the AI revise the plan from the feedback ==")
    if args.captain == "api":
        r = await api.call("POST", f"/api/plans/{plan['id']}/revise", json=captain)
        if r.status_code != 200:
            say(f"  HTTP {r.status_code}: {r.text}")
            return 1
        revised = r.json()
    else:

        async def find_revision():
            plans = (await api.call("GET", "/api/plans", params={"limit": 20})).json()
            return next(
                (p for p in plans if p["request"].startswith(f"revise {plan['id']}:")), None
            )

        revised = await api.wait_for(find_revision, "press Revise with AI")
    show_plan(revised)
    say(f"  rationale: {revised['plan']['rationale']}")
    if revised["status"] != "pending":
        return 1

    say(f"\n== 5. Round 2: {args.voters} members vote on the revision ==")
    review = await api.vote_round(revised["id"], args.voters, args.round2_good, rng)
    if review["verdict"] != "looks_good":
        say("  the community still isn't convinced; stopping here")
        return 1

    say("\n== 6. Captain approves -> Guildgate applies it to Flagsmith ==")
    if args.captain == "api":
        r = await api.call("POST", f"/api/plans/{revised['id']}/approve", json=captain)
        applied = r.json()
        if r.status_code != 200:
            say(f"  HTTP {r.status_code}: {applied}")
            return 1
    else:

        async def applied_yet():
            p = (await api.call("GET", f"/api/plans/{revised['id']}")).json()
            return p if p["status"] in ("applied", "failed") else None

        applied = await api.wait_for(applied_yet, "press Approve")
    say(f"  status: {applied['status']}")
    for result in (applied.get("receipt") or {}).get("results", []):
        a = result["action"]
        say(
            f"    {'ok ' if result['ok'] else 'ERR'} {a['type']} {a.get('feature') or a.get('segment')}"
        )

    touched = {
        (a["feature"], a["environment"])
        for a in revised["plan"]["actions"]
        if a.get("feature") and a.get("environment")
    }
    for feature, environment in sorted(touched):
        if True:
            action = {"feature": feature, "environment": environment}
            state = await flag_state(action["feature"], action["environment"])
            say(
                f"  read back from Flagsmith: {action['feature']} in {action['environment']}: {state}"
            )
    await api.client.aclose()
    return 0 if applied["status"] == "applied" else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--guildgate", default="http://localhost:8080")
    parser.add_argument("--guild-id", type=int, default=get_settings().discord_guild_id or 1)
    parser.add_argument("--requester-id", type=int, default=1)
    parser.add_argument("--captain", choices=["api", "discord"], default="api")
    parser.add_argument("--request", default=REQUEST)
    parser.add_argument("--plan-id", help="vote on a plan already posted in Discord")
    parser.add_argument("--voters", type=int, default=400)
    parser.add_argument("--round1-good", type=float, default=0.35)
    parser.add_argument("--round2-good", type=float, default=0.82)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--enable-review", action="store_true", help=f"turn {REVIEW_FLAG} on")
    parser.add_argument("--quorum", type=int, default=300)
    parser.add_argument("--approve-share", type=float, default=0.6)
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
