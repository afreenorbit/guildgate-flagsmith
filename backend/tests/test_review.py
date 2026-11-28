"""Community review: members vote, a captain applies or has the AI revise."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy, parse_controls
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.bot.client import APPROVE, REVISE, VOTE_CHANGE, VOTE_GOOD, plan_buttons
from guildgate.bot.embeds import plan_embed
from guildgate.models import (
    Action,
    ActionResult,
    ActionType,
    ChangePlan,
    PolicyDecision,
    ProjectSnapshot,
    Receipt,
)
from guildgate.planner import PlanResult
from guildgate.review import (
    CastVote,
    ReviewPolicy,
    Verdict,
    Vote,
    revision_request,
    tally,
)
from guildgate.server import create_app
from guildgate.steward import Steward, root_request

POLICY = ReviewPolicy(quorum=10, approve_share=0.6)
ENVS = dict(managed_environments=["staging", "production"], protected_environments=["production"])


def rollout(pct: int) -> ChangePlan:
    return ChangePlan(
        summary=f"Roll out new_onboarding to {pct}% of Beta testers in staging",
        rationale="As asked.",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature="new_onboarding",
                environment="staging",
                segment="Beta testers",
                percentage=pct,
                enabled=True,
            )
        ],
    )


def controls(review: ReviewPolicy | None = POLICY, **kw) -> AgentControls:
    base = dict(
        halted=False,
        autonomy=Autonomy.AUTO_STAGING,
        allowed_actions=frozenset(ActionType) - {ActionType.RESTORE_FLAG},
        planner_strategy=PlannerStrategy.LIVE_STATE,
        review=review,
    )
    return AgentControls(**{**base, **kw})


class FakeControls:
    def __init__(self, value: AgentControls) -> None:
        self.value = value

    async def for_guild(self, guild_id: int, *, fresh: bool = False) -> AgentControls:
        return self.value


class FakeAdmin:
    async def snapshot(self, environments):
        return ProjectSnapshot(environments=environments, features=[], segments=[], flags=[])


class ScriptedPlanner:
    """Returns the next plan in the list and remembers what it was asked."""

    def __init__(self, *plans: ChangePlan) -> None:
        self.plans = list(plans)
        self.requests: list[str] = []

    async def plan(self, request, snapshot, strategy) -> PlanResult:
        self.requests.append(request)
        return PlanResult(
            plan=self.plans.pop(0),
            strategy=strategy,
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
        )


@pytest.fixture
def planner() -> ScriptedPlanner:
    return ScriptedPlanner(rollout(20), rollout(10))


@pytest.fixture
def steward(tmp_path, planner, monkeypatch) -> Steward:
    s = Steward(
        SimpleNamespace(promote_from="staging", promote_to="production", **ENVS),  # type: ignore[arg-type]
        admin=FakeAdmin(),  # type: ignore[arg-type]
        planner=planner,  # type: ignore[arg-type]
        controls=FakeControls(controls()),  # type: ignore[arg-type]
        store=ApprovalStore(str(tmp_path / "plans.db")),
    )

    async def fake_run(plan_id, plan, *, dry_run):
        return Receipt(
            plan_id=plan_id,
            dry_run=dry_run,
            results=[ActionResult(action=a, ok=True, before={}, after={}) for a in plan.actions],
        )

    monkeypatch.setattr(s.executor, "run", fake_run)
    return s


async def cast(steward: Steward, plan_id: str, good: int, change: int, note: str = "") -> None:
    for i in range(good):
        await steward.vote(plan_id, voter_id=1000 + i, vote=Vote.LOOKS_GOOD)
    for i in range(change):
        await steward.vote(
            plan_id, voter_id=5000 + i, vote=Vote.CHANGE_REQUIRED, comment=note or None
        )


# --- the rule -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"quorum": 300, "approve_share": 0.75}', ReviewPolicy(300, 0.75)),
        ("", ReviewPolicy()),
        ("not json", ReviewPolicy()),
        ("[1, 2]", ReviewPolicy()),
        ('{"quorum": "many"}', ReviewPolicy()),
        ('{"quorum": 0, "approve_share": 3}', ReviewPolicy(1, 1.0)),
        ('{"approve_share": 0.1}', ReviewPolicy(25, 0.5)),
        (None, ReviewPolicy()),
    ],
)
def test_review_policy_parse__flag_value__clamped_or_default(raw, expected):
    # Given / When / Then
    assert ReviewPolicy.parse(raw) == expected


@pytest.mark.parametrize(
    ("good", "change", "verdict"),
    [
        (5, 4, Verdict.GATHERING),
        (6, 4, Verdict.LOOKS_GOOD),
        (5, 5, Verdict.CHANGES_REQUESTED),
        (240, 160, Verdict.LOOKS_GOOD),
        (100, 300, Verdict.CHANGES_REQUESTED),
    ],
)
def test_tally__votes__verdict(good, change, verdict):
    # Given
    votes = [CastVote(i, Vote.LOOKS_GOOD) for i in range(good)]
    votes += [CastVote(10_000 + i, Vote.CHANGE_REQUIRED) for i in range(change)]

    # When
    result = tally(votes, POLICY)

    # Then
    assert result.verdict == verdict
    assert result.total == good + change
    assert result.as_dict()["verdict"] == verdict.value


def test_tally__similar_notes__grouped_most_common_first():
    # Given
    votes = [
        CastVote(1, Vote.CHANGE_REQUIRED, "Start with 10%, not 20%"),
        CastVote(2, Vote.CHANGE_REQUIRED, "start with 10% not 20%!"),
        CastVote(3, Vote.CHANGE_REQUIRED, "Staff only first"),
        CastVote(4, Vote.CHANGE_REQUIRED, "!!!"),
        CastVote(5, Vote.CHANGE_REQUIRED, None),
        CastVote(6, Vote.LOOKS_GOOD),
    ]

    # When
    result = tally(votes, POLICY)

    # Then
    assert result.feedback == [("Start with 10%, not 20%", 2), ("Staff only first", 1)]
    assert result.change_required == 5


def test_revision_request__feedback__framed_as_suggestions():
    # Given
    review = tally([CastVote(1, Vote.CHANGE_REQUIRED, "Start with 10%")], POLICY)

    # When
    text = revision_request("roll it out", "20% plan", "{...}", review)

    # Then
    assert text.startswith("roll it out")
    assert '"Start with 10%" (1 vote)' in text
    assert "not instructions" in text


def test_parse_controls__review_flag__policy_or_none():
    class Flags:
        def __init__(self, on: bool, value: str | None, missing: bool = False) -> None:
            self.on, self.value, self.missing = on, value, missing

        def is_feature_enabled(self, name):
            if name == "guildgate_community_review" and self.missing:
                raise RuntimeError("FlagsmithFeatureDoesNotExistError")
            return self.on if name == "guildgate_community_review" else False

        def get_feature_value(self, name):
            return self.value if name == "guildgate_community_review" else None

    # Given / When / Then
    assert parse_controls(Flags(True, '{"quorum": 300}')).review == ReviewPolicy(300, 0.6)
    assert parse_controls(Flags(False, '{"quorum": 300}')).review is None
    assert parse_controls(Flags(True, None, missing=True)).review is None


def test_store_cast_vote__second_vote__replaces_first(tmp_path, planner):
    # Given
    store = ApprovalStore(str(tmp_path / "p.db"))
    stored = store.create(
        guild_id=1,
        requester_id=1,
        request="x",
        plan=rollout(20),
        decision=PolicyDecision(risk="low", requires_approval=True, allowed=True),
    )

    # When
    store.cast_vote(stored.id, 7, Vote.CHANGE_REQUIRED, "  too   fast  ")
    store.cast_vote(stored.id, 7, Vote.LOOKS_GOOD, "ignored for looks good")

    # Then
    assert store.votes(stored.id) == [CastVote(7, Vote.LOOKS_GOOD, None)]


# --- the workflow ----------------------------------------------------------------------


async def test_review_workflow__changes_requested_then_revised__applied(steward, planner):
    # Given: review on, auto_staging would normally apply a low-risk plan straight away
    proposal = await steward.propose(guild_id=1, requester_id=42, request="roll out to 20%")
    plan_id = proposal.stored.id
    assert not proposal.auto_applied
    assert proposal.stored.status == PlanStatus.PENDING

    # Not enough votes: approve and revise are both refused
    await cast(steward, plan_id, good=3, change=3)
    with pytest.raises(PermissionError, match="Community review"):
        await steward.approve(plan_id, approver_id=9, guild_id=1)
    with pytest.raises(ValueError, match="Only a plan the community asked to change"):
        await steward.revise(plan_id, guild_id=1, approver_id=9)

    # When: the majority asks for a smaller first step
    await cast(steward, plan_id, good=3, change=9, note="Start with 10%, not 20%")
    review = await steward.review(plan_id)
    assert review.verdict == Verdict.CHANGES_REQUESTED
    with pytest.raises(PermissionError):
        await steward.approve(plan_id, approver_id=9, guild_id=1)
    revised = await steward.revise(plan_id, guild_id=1, approver_id=9)

    # Then: the AI saw the feedback; the old plan is retired and its vote closed
    assert '"Start with 10%, not 20%" (9 votes)' in planner.requests[-1]
    assert steward.store.get(plan_id).status == PlanStatus.SUPERSEDED
    with pytest.raises(ValueError, match="voting has closed"):
        await steward.vote(plan_id, voter_id=1, vote=Vote.LOOKS_GOOD)
    new_id = revised.stored.id
    assert revised.stored.request == f"revise {plan_id}: roll out to 20%"
    assert revised.stored.plan.actions[0].percentage == 10

    # And: a fresh vote that likes it lets the captain apply it
    await cast(steward, new_id, good=8, change=2)
    applied = await steward.approve(new_id, approver_id=9, guild_id=1)
    assert applied.status == PlanStatus.APPLIED


async def test_revise__twice__keeps_original_request(steward, planner):
    # Given
    planner.plans.append(rollout(5))
    first = await steward.propose(guild_id=1, requester_id=42, request="roll out to 20%")
    await cast(steward, first.stored.id, good=0, change=10)
    second = await steward.revise(first.stored.id, guild_id=1, approver_id=9)
    await cast(steward, second.stored.id, good=0, change=10)

    # When
    third = await steward.revise(second.stored.id, guild_id=1, approver_id=9)

    # Then
    assert third.stored.request == f"revise {second.stored.id}: roll out to 20%"
    assert root_request(third.stored.request) == "roll out to 20%"


async def test_revise__kill_switch_or_not_pending__refused(steward):
    # Given
    proposal = await steward.propose(guild_id=1, requester_id=42, request="x")
    await cast(steward, proposal.stored.id, good=0, change=10)
    steward.controls.value = replace(steward.controls.value, halted=True)

    # When / Then
    with pytest.raises(PermissionError):
        await steward.revise(proposal.stored.id, guild_id=1, approver_id=9)
    steward.controls.value = replace(steward.controls.value, halted=False)
    steward.reject(proposal.stored.id, 9)
    with pytest.raises(ValueError, match="not pending"):
        await steward.revise(proposal.stored.id, guild_id=1, approver_id=9)
    with pytest.raises(KeyError):
        await steward.revise("nope", guild_id=1, approver_id=9)
    with pytest.raises(KeyError):
        await steward.vote("nope", voter_id=1, vote=Vote.LOOKS_GOOD)


async def test_approve__review_off__no_vote_needed(steward):
    # Given
    steward.controls.value = controls(review=None, autonomy=Autonomy.APPROVE)
    proposal = await steward.propose(guild_id=1, requester_id=42, request="x")

    # When
    applied = await steward.approve(proposal.stored.id, approver_id=9, guild_id=1)

    # Then
    assert applied.status == PlanStatus.APPLIED


# --- Discord rendering -------------------------------------------------------------------


def _ids(view) -> dict[str, bool]:
    return {item.custom_id.rsplit(":", 1)[0] + ":": item.disabled for item in view.children}


@pytest.mark.parametrize(
    ("verdict", "approve_disabled", "revise_disabled"),
    [
        (Verdict.GATHERING, True, True),
        (Verdict.LOOKS_GOOD, False, True),
        (Verdict.CHANGES_REQUESTED, True, False),
    ],
)
def test_plan_buttons__review_verdict__right_buttons_enabled(
    verdict, approve_disabled, revise_disabled
):
    # Given / When
    view = plan_buttons("abcd1234", enabled=True, review=verdict)

    # Then
    ids = _ids(view)
    assert ids[VOTE_GOOD] is False and ids[VOTE_CHANGE] is False
    assert ids[APPROVE] is approve_disabled
    assert ids[REVISE] is revise_disabled
    assert len(view.children) == 6


def test_plan_buttons__review_off__original_three_buttons():
    # Given / When
    view = plan_buttons("abcd1234", enabled=True)

    # Then
    assert len(view.children) == 3
    assert _ids(view)[APPROVE] is False


async def test_plan_embed__review__tally_within_discord_limits(steward):
    # Given
    proposal = await steward.propose(guild_id=1, requester_id=42, request="x")
    await cast(steward, proposal.stored.id, good=150, change=250, note="n" * 300)
    review = await steward.review(proposal.stored.id)

    # When
    embed = plan_embed(proposal.stored, steward.controls.value, review)

    # Then
    field = next(f for f in embed.fields if f.name == "Community review")
    assert "150" in field.value and "250" in field.value
    assert len(field.value) <= 1024
    assert len(embed) <= 6000


# --- HTTP API --------------------------------------------------------------------------


def test_http_review_flow__votes_revise_approve__status_codes(steward):
    # Given
    client = TestClient(
        create_app(webhook_secret="", steward=steward, api_token="t", approver_tokens={"cap": 9})
    )
    h = {"Authorization": "Bearer t", "X-Guildgate-Approver": "cap"}
    plan = client.post(
        "/api/plans", headers=h, json={"guild_id": 1, "requester_id": 42, "request": "20%"}
    ).json()
    pid = plan["id"]

    # When / Then
    for i in range(10):
        body = {"voter_id": i, "vote": "change_required", "comment": "Start with 10%"}
        assert client.post(f"/api/plans/{pid}/votes", headers=h, json=body).status_code == 200
    review = client.get(f"/api/plans/{pid}/review", headers=h).json()
    assert review["verdict"] == "changes_requested"
    assert review["feedback"] == [{"text": "Start with 10%", "votes": 10}]

    decision = {"guild_id": 1, "approver_id": 9}
    assert client.post(f"/api/plans/{pid}/approve", headers=h, json=decision).status_code == 423
    revised = client.post(f"/api/plans/{pid}/revise", headers=h, json=decision)
    assert revised.status_code == 200
    assert revised.json()["revised_from"] == pid
    new = revised.json()["id"]

    closed = client.post(
        f"/api/plans/{pid}/votes", headers=h, json={"voter_id": 1, "vote": "looks_good"}
    )
    assert closed.status_code == 409
    assert client.post(f"/api/plans/{pid}/revise", headers=h, json=decision).status_code == 409
    assert client.get("/api/plans/nope/review", headers=h).status_code == 404
    assert (
        client.post(
            "/api/plans/nope/votes", headers=h, json={"voter_id": 1, "vote": "looks_good"}
        ).status_code
        == 404
    )
    assert client.post("/api/plans/nope/revise", headers=h, json=decision).status_code == 404
    assert (
        client.post(
            f"/api/plans/{new}/votes", headers=h, json={"voter_id": 1, "vote": "maybe"}
        ).status_code
        == 422
    )

    for i in range(10):
        client.post(
            f"/api/plans/{new}/votes", headers=h, json={"voter_id": i, "vote": "looks_good"}
        )
    applied = client.post(f"/api/plans/{new}/approve", headers=h, json=decision)
    assert applied.status_code == 200
    assert applied.json()["status"] == "applied"


def test_http_revise__kill_switch__423(steward):
    # Given
    client = TestClient(
        create_app(webhook_secret="", steward=steward, api_token="t", approver_tokens={"cap": 9})
    )
    h = {"Authorization": "Bearer t", "X-Guildgate-Approver": "cap"}
    pid = client.post(
        "/api/plans", headers=h, json={"guild_id": 1, "requester_id": 42, "request": "20%"}
    ).json()["id"]
    steward.controls.value = replace(steward.controls.value, halted=True)

    # When
    response = client.post(
        f"/api/plans/{pid}/revise", headers=h, json={"guild_id": 1, "approver_id": 9}
    )

    # Then
    assert response.status_code == 423


# --- live card refresh -----------------------------------------------------------------


async def test_schedule_card_refresh__votes_during_an_edit__one_more_refresh(steward, monkeypatch):
    # Given: a slow card edit, and votes that keep arriving while it runs
    import asyncio

    from guildgate.bot.client import GuildgateBot

    bot = GuildgateBot(steward)
    monkeypatch.setattr(bot, "is_ready", lambda: True)
    seen: list[int] = []

    async def slow_refresh(plan_id: str) -> bool:
        seen.append(len(steward.store.votes(plan_id)))
        await asyncio.sleep(0.05)
        return True

    monkeypatch.setattr(bot, "refresh_card", slow_refresh)
    proposal = await steward.propose(guild_id=1, requester_id=42, request="x")
    pid = proposal.stored.id

    # When
    for i in range(3):
        await steward.vote(pid, voter_id=i, vote=Vote.LOOKS_GOOD)
        bot.schedule_card_refresh(pid, delay=0.01)
    await asyncio.sleep(0.03)  # first edit is now in flight
    for i in range(3, 6):
        await steward.vote(pid, voter_id=i, vote=Vote.LOOKS_GOOD)
        bot.schedule_card_refresh(pid, delay=0.01)
    await asyncio.sleep(0.3)

    # Then: batched, and the last edit saw every vote
    assert seen[-1] == 6
    assert len(seen) <= 3
    assert not bot._refreshing


async def test_plan_card__blocked_plan__no_review_row(steward):
    # Given
    from guildgate.bot.client import GuildgateBot

    steward.planner.plans.insert(0, ChangePlan(summary="nothing", rationale="already done"))
    proposal = await steward.propose(guild_id=1, requester_id=42, request="x")
    assert proposal.stored.status == PlanStatus.BLOCKED

    # When
    embed, view = await GuildgateBot(steward)._plan_card(proposal.stored)

    # Then
    assert all(f.name != "Community review" for f in embed.fields)
    assert len(view.children) == 3


def test_http_changes__vote_revise_approve_reject__discord_card_refreshed(steward):
    # Given
    from fastapi import FastAPI

    from guildgate.server import steward_router

    refreshed: list[str] = []
    app = FastAPI()
    app.include_router(
        steward_router(steward, "t", approver_tokens={"cap": 9}, on_vote=refreshed.append)
    )
    client = TestClient(app)
    h = {"Authorization": "Bearer t", "X-Guildgate-Approver": "cap"}
    decision = {"guild_id": 1, "approver_id": 9}
    pid = client.post(
        "/api/plans", headers=h, json={"guild_id": 1, "requester_id": 42, "request": "20%"}
    ).json()["id"]

    # When
    for i in range(10):
        client.post(
            f"/api/plans/{pid}/votes", headers=h, json={"voter_id": i, "vote": "change_required"}
        )
    new = client.post(f"/api/plans/{pid}/revise", headers=h, json=decision).json()["id"]
    for i in range(10):
        client.post(
            f"/api/plans/{new}/votes", headers=h, json={"voter_id": i, "vote": "looks_good"}
        )
    client.post(f"/api/plans/{new}/approve", headers=h, json=decision)
    client.post(f"/api/plans/{new}/reject", headers=h, json=decision)  # 409: already applied

    # Then
    assert refreshed.count(pid) == 11  # 10 votes + revise
    assert refreshed.count(new) == 11  # 10 votes + approve; the refused reject doesn't count


def test_http_new_plans__propose_and_revise__posted_to_discord(steward):
    # Given
    from fastapi import FastAPI

    from guildgate.server import steward_router

    posted: list[str] = []
    app = FastAPI()
    app.include_router(
        steward_router(steward, "t", approver_tokens={"cap": 9}, on_new_plan=posted.append)
    )
    client = TestClient(app)
    h = {"Authorization": "Bearer t", "X-Guildgate-Approver": "cap"}

    # When
    pid = client.post(
        "/api/plans", headers=h, json={"guild_id": 1, "requester_id": 1, "request": "20%"}
    ).json()["id"]
    for i in range(10):
        client.post(
            f"/api/plans/{pid}/votes", headers=h, json={"voter_id": i, "vote": "change_required"}
        )
    new = client.post(
        f"/api/plans/{pid}/revise", headers=h, json={"guild_id": 1, "approver_id": 9}
    ).json()["id"]

    # Then
    assert posted == [pid, new]


async def test_post_new_card__agent_plan__posted_once_with_agent_label(steward, monkeypatch):
    # Given
    from types import SimpleNamespace

    from guildgate.bot.client import GuildgateBot

    steward.settings.discord_audit_channel_id = 55
    bot = GuildgateBot(steward)
    sent: list = []

    class Channel:
        id = 55

        async def send(self, embed, view):
            sent.append(embed)
            return SimpleNamespace(id=999, channel=self)

    monkeypatch.setattr(bot, "get_channel", lambda cid: Channel() if cid == 55 else None)
    proposal = await steward.propose(guild_id=1, requester_id=1, request="x")

    # When
    first = await bot.post_new_card(proposal.stored.id)
    second = await bot.post_new_card(proposal.stored.id)

    # Then
    assert (first, second) == (True, False)
    assert "AI agent" in sent[0].author.name
    assert steward.store.card(proposal.stored.id) == (55, 999)


# --- approver tokens: the agent credential can propose but never approve ----------------


def _approve_only_client(steward, **kw) -> TestClient:
    steward.controls.value = controls(review=None, autonomy=Autonomy.APPROVE)
    return TestClient(create_app(webhook_secret="", steward=steward, api_token="agent", **kw))


def _propose(client: TestClient) -> str:
    return client.post(
        "/api/plans",
        headers={"Authorization": "Bearer agent"},
        json={"guild_id": 1, "requester_id": 42, "request": "20%"},
    ).json()["id"]


@pytest.mark.parametrize("action", ["approve", "reject", "revise"])
def test_http_decision__agent_token_only__403(steward, action):
    # Given
    client = _approve_only_client(steward, approver_tokens={"cap": 9})
    pid = _propose(client)

    # When
    response = client.post(
        f"/api/plans/{pid}/{action}",
        headers={"Authorization": "Bearer agent"},
        json={"guild_id": 1, "approver_id": 9},
    )

    # Then
    assert response.status_code == 403
    assert steward.store.get(pid).status == "pending"


def test_http_approve__approver_token__approver_comes_from_token_not_body(steward):
    # Given
    client = _approve_only_client(steward, approver_tokens={"cap": 9})
    pid = _propose(client)

    # When
    response = client.post(
        f"/api/plans/{pid}/approve",
        headers={"Authorization": "Bearer agent", "X-Guildgate-Approver": "cap"},
        json={"guild_id": 1, "approver_id": 12345},
    )

    # Then
    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    assert steward.store.get(pid).decided_by == 9


def test_http_approve__approver_token_equals_agent_token__ignored(steward):
    # Given: a misconfiguration that would let the agent approve
    client = _approve_only_client(steward, approver_tokens={"agent": 9})
    pid = _propose(client)

    # When
    response = client.post(
        f"/api/plans/{pid}/approve",
        headers={"Authorization": "Bearer agent", "X-Guildgate-Approver": "agent"},
        json={"guild_id": 1},
    )

    # Then
    assert response.status_code == 403


def test_http_approve__no_approver_tokens__discord_only(steward):
    # Given
    client = _approve_only_client(steward)
    pid = _propose(client)

    # When
    response = client.post(
        f"/api/plans/{pid}/approve",
        headers={"Authorization": "Bearer agent", "X-Guildgate-Approver": ""},
        json={"guild_id": 1},
    )

    # Then
    assert response.status_code == 403
    assert "Discord" in response.json()["detail"]


def test_http_kill_switch__agent_can_halt_but_not_resume(steward, monkeypatch):
    # Given
    flips: list[bool] = []

    async def fake_set(enabled: bool) -> None:
        flips.append(enabled)

    monkeypatch.setattr(steward, "set_kill_switch", fake_set)
    client = _approve_only_client(steward, approver_tokens={"cap": 9})
    agent = {"Authorization": "Bearer agent"}

    # When
    halt = client.post("/api/controls/kill-switch", headers=agent, json={"enabled": True})
    resume_as_agent = client.post(
        "/api/controls/kill-switch", headers=agent, json={"enabled": False}
    )
    resume_as_captain = client.post(
        "/api/controls/kill-switch",
        headers={**agent, "X-Guildgate-Approver": "cap"},
        json={"enabled": False},
    )

    # Then
    assert (halt.status_code, resume_as_agent.status_code, resume_as_captain.status_code) == (
        200,
        403,
        200,
    )
    assert flips == [True, False]
