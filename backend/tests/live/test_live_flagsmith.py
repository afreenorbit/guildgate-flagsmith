"""Live tests against a real (self-hosted) Flagsmith, set up by guildgate-bootstrap.

Run inside docker compose, where the Flagsmith SDK and the server are available:

    docker compose --profile test run --rm tests

Each test creates its own uniquely named flags and segments and deletes them afterwards,
so the bootstrap data (and any experiment) is left alone. No Claude calls are made: a
scripted planner stands in for the model.
"""

from __future__ import annotations

import contextlib
import os
import uuid

import pytest
from fastapi.testclient import TestClient

from guildgate.agent_controls import KILL_SWITCH, AgentControlClient, Autonomy, PlannerStrategy
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.config import Settings
from guildgate.executor import Executor
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError
from guildgate.models import Action, ActionType, ChangePlan, TraitCondition
from guildgate.planner import PlanResult
from guildgate.review import REVIEW_FLAG
from guildgate.rolesync import ProductFlags
from guildgate.server import create_app
from guildgate.steward import Steward

pytestmark = pytest.mark.skipif(
    not os.environ.get("GUILDGATE_LIVE_TESTS"), reason="set GUILDGATE_LIVE_TESTS=1"
)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(database_path=str(tmp_path / "live.sqlite3"), api_token="test-token")


@pytest.fixture
async def admin(settings: Settings):
    client = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    yield client
    await client.aclose()


@pytest.fixture
async def temp_feature(admin: FlagsmithAdmin):
    feature = await admin.create_feature(f"live_{uuid.uuid4().hex[:8]}", "live test")
    created_segments: list[int] = []
    yield feature, created_segments
    await admin.delete_feature(feature.id)
    for segment_id in created_segments:
        with contextlib.suppress(FlagsmithError):
            await admin.delete_segment(segment_id)


async def _set_review(admin: FlagsmithAdmin, enabled: bool, value: str | None) -> None:
    env = await admin.environment("guildgate-control")
    feature = await admin.feature(REVIEW_FLAG)
    await admin.patch_flag(
        env.api_key,
        feature.id,
        {
            "environment_default": {
                "enabled": enabled,
                "value": {"type": "string", "value": value} if value else None,
            }
        },
    )


@pytest.fixture(autouse=True)
async def review_off(admin: FlagsmithAdmin):
    """Most live tests exercise the one-person approval path, so community review is
    switched off around each test and put back exactly as it was afterwards."""
    env = await admin.environment("guildgate-control")
    feature = await admin.feature(REVIEW_FLAG)
    default = (await admin.get_flag(env.api_key, feature.id))["environment_default"]
    await _set_review(admin, False, None)
    yield
    raw = default.get("value")
    value = raw.get("value") if isinstance(raw, dict) else raw
    await _set_review(admin, bool(default.get("enabled")), value)


async def _segment_id(admin: FlagsmithAdmin, name: str) -> int:
    return (await admin.segment(name)).id


async def test_live_snapshot__bootstrap_project__lists_flags_per_environment(admin):
    # Given / When
    snapshot = await admin.snapshot(["staging", "production"])

    # Then
    assert set(snapshot.environments) == {"staging", "production"}
    assert {"new_onboarding", "guildgate_kill_switch"} <= set(snapshot.features)
    assert {"Beta testers", "Supporters", "Staff"} <= {s["name"] for s in snapshot.segments}
    assert any(f.feature == "new_onboarding" and f.environment == "staging" for f in snapshot.flags)


async def test_live_executor__full_lifecycle__every_action_type_applies(admin, temp_feature):
    # Given
    feature, created_segments = temp_feature
    executor = Executor(admin)
    staging = await admin.environment("staging")
    vip = f"VIP {feature.name}"

    def plan(*actions: Action) -> ChangePlan:
        return ChangePlan(summary="live", rationale="live", actions=list(actions))

    # When: 25% of beta testers
    rollout = Action(
        type=ActionType.SET_SEGMENT_OVERRIDE,
        feature=feature.name,
        environment="staging",
        segment="Beta testers",
        percentage=25,
    )
    receipt = await executor.run("p1", plan(rollout), dry_run=False)
    derived_id = await _segment_id(admin, "Beta testers (25%)")
    created_segments.append(derived_id)

    # Then
    assert receipt.ok, receipt
    derived = await admin.segment("Beta testers (25%)")
    conditions = {
        (c["operator"], c.get("property"), c["value"])
        for rule in derived.rules
        for r in rule.get("rules", [])
        for c in r.get("conditions", [])
    }
    assert ("PERCENTAGE_SPLIT", None, "25") in conditions or (
        "PERCENTAGE_SPLIT",
        "",
        "25",
    ) in conditions
    assert ("EQUAL", "beta_tester", "true") in conditions
    flag = await admin.get_flag(staging.api_key, feature.id)
    assert [o["segment"]["id"] for o in flag["segment_overrides"]] == [derived_id]

    # When: a dry-run kill switch changes nothing
    kill = Action(type=ActionType.KILL_SWITCH, feature=feature.name, environment="staging")
    dry = await executor.run("p2", plan(kill), dry_run=True)

    # Then
    assert dry.ok and dry.results[0].after["segment_overrides"][0]["enabled"] is False
    assert (await admin.get_flag(staging.api_key, feature.id))["segment_overrides"][0][
        "enabled"
    ] is True

    # When: set a value, turn on for everyone, then the real kill switch
    receipt = await executor.run(
        "p3",
        plan(
            Action(
                type=ActionType.SET_VALUE,
                feature=feature.name,
                environment="staging",
                value="hello",
            ),
            Action(
                type=ActionType.SET_ENABLED,
                feature=feature.name,
                environment="staging",
                enabled=True,
            ),
            kill,
        ),
        dry_run=False,
    )

    # Then
    assert receipt.ok, receipt
    flag = await admin.get_flag(staging.api_key, feature.id)
    assert flag["environment_default"]["enabled"] is False
    assert flag["environment_default"]["value"]["value"] == "hello"
    assert all(o["enabled"] is False for o in flag["segment_overrides"])

    # When: create a segment, override it, then remove the beta override
    receipt = await executor.run(
        "p4",
        plan(
            Action(
                type=ActionType.CREATE_SEGMENT,
                segment=vip,
                conditions=[TraitCondition(trait="vip", value="true")],
            ),
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment=vip,
                enabled=True,
            ),
            Action(
                type=ActionType.REMOVE_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment="Beta testers (25%)",
            ),
        ),
        dry_run=False,
    )
    vip_id = await _segment_id(admin, vip)
    created_segments.append(vip_id)

    # Then
    assert receipt.ok, receipt
    flag = await admin.get_flag(staging.api_key, feature.id)
    assert [(o["segment"]["id"], o["enabled"]) for o in flag["segment_overrides"]] == [
        (vip_id, True)
    ]


async def test_live_agent_controls__kill_switch_flipped__agent_halts(admin, settings):
    # Given
    controls = AgentControlClient(settings.control_environment_key, settings.flagsmith_url)
    env = await admin.environment("guildgate-control")
    kill = await admin.feature(KILL_SWITCH)
    guild = int(uuid.uuid4().int % 10**12)

    before = await controls.for_guild(guild)
    try:
        # When
        await admin.patch_flag(env.api_key, kill.id, {"environment_default": {"enabled": True}})
        during = await controls.for_guild(guild, fresh=True)
    finally:
        await admin.patch_flag(env.api_key, kill.id, {"environment_default": {"enabled": False}})
    after = await controls.for_guild(guild, fresh=True)

    # Then
    assert not before.halted and before.autonomy == "approve"
    # archive/unarchive are gated by the cleanup and rollback paths in policy, not by
    # guildgate_allowed_actions, so installs bootstrapped before they existed still pass.
    cleanup_only = {ActionType.ARCHIVE_FEATURE, ActionType.UNARCHIVE_FEATURE}
    assert set(ActionType) - cleanup_only <= set(before.allowed_actions)
    assert before.planner_strategy in set(PlannerStrategy)
    assert during.halted
    assert not after.halted


class ScriptedPlanner:
    """Stands in for Claude: returns a fixed plan for any request."""

    def __init__(self, plan: ChangePlan) -> None:
        self._plan = plan

    async def plan(self, request, snapshot, strategy) -> PlanResult:
        assert "new_onboarding" in snapshot.features  # the steward passed live state
        return PlanResult(
            plan=self._plan, strategy=strategy, input_tokens=0, output_tokens=0, latency_ms=0
        )


async def test_live_steward_api__propose_dry_run_approve__applies_and_records(
    admin, settings, temp_feature
):
    # Given
    feature, _ = temp_feature
    plan = ChangePlan(
        summary="Supporters get it",
        rationale="asked",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment="Supporters",
                enabled=True,
            )
        ],
    )
    # The app runs on TestClient's own event loop, so it gets its own Flagsmith client.
    steward = Steward(
        settings,
        admin=FlagsmithAdmin(
            settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
        ),
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    app = create_app(
        webhook_secret="", steward=steward, api_token="test-token", approver_tokens={"cap": 2}
    )
    auth = {"Authorization": "Bearer test-token"}
    captain_auth = {**auth, "X-Guildgate-Approver": "cap"}
    guild = 777

    # When
    with TestClient(app) as client:
        unauthorised = client.post("/api/plans", json={})
        proposed = client.post(
            "/api/plans", headers=auth, json={"guild_id": guild, "requester_id": 1, "request": "x"}
        ).json()
        plan_id = proposed["id"]
        dry = client.post(f"/api/plans/{plan_id}/dry-run", headers=auth).json()
        agent_only = client.post(
            f"/api/plans/{plan_id}/approve",
            headers=auth,
            json={"guild_id": guild, "approver_id": 2},
        )
        applied = client.post(
            f"/api/plans/{plan_id}/approve",
            headers=captain_auth,
            json={"guild_id": guild, "approver_id": 2},
        ).json()
        again = client.post(
            f"/api/plans/{plan_id}/approve",
            headers=captain_auth,
            json={"guild_id": guild, "approver_id": 2},
        )

    # Then
    assert unauthorised.status_code == 401
    assert agent_only.status_code == 403
    assert proposed["status"] == PlanStatus.PENDING and proposed["decision"]["risk"] == "low"
    assert dry["dry_run"] is True and dry["results"][0]["ok"]
    assert applied["status"] == PlanStatus.APPLIED and applied["receipt"]["results"][0]["ok"]
    assert again.status_code == 409
    staging = await admin.environment("staging")
    supporters = await admin.segment("Supporters")
    flag = await admin.get_flag(staging.api_key, feature.id)
    assert [(o["segment"]["id"], o["enabled"]) for o in flag["segment_overrides"]] == [
        (supporters.id, True)
    ]


async def test_live_steward__kill_switch_on__pending_plan_cannot_be_approved(
    admin, settings, temp_feature
):
    # Given
    feature, _ = temp_feature
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(
                type=ActionType.SET_ENABLED,
                feature=feature.name,
                environment="staging",
                enabled=False,
            )
        ],
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    proposal = await steward.propose(guild_id=5, requester_id=1, request="x")
    env = await admin.environment("guildgate-control")
    kill = await admin.feature(KILL_SWITCH)

    # When
    await admin.patch_flag(env.api_key, kill.id, {"environment_default": {"enabled": True}})
    try:
        with pytest.raises(PermissionError):
            await steward.approve(proposal.stored.id, approver_id=2, guild_id=5)
    finally:
        await admin.patch_flag(env.api_key, kill.id, {"environment_default": {"enabled": False}})

    # Then
    assert steward.store.get(proposal.stored.id).status == PlanStatus.PENDING


async def test_live_rolesync__beta_role_granted__feature_turns_on(admin, settings, temp_feature):
    # Given: the temp feature is on for Beta testers only
    feature, _ = temp_feature
    executor = Executor(admin)
    await executor.run(
        "p",
        ChangePlan(
            summary="s",
            rationale="r",
            actions=[
                Action(
                    type=ActionType.SET_SEGMENT_OVERRIDE,
                    feature=feature.name,
                    environment="staging",
                    segment="Beta testers",
                    enabled=True,
                )
            ],
        ),
        dry_run=False,
    )
    product = ProductFlags(settings.product_environment_key, settings.flagsmith_url)
    member = int(uuid.uuid4().int % 10**15)
    roles = settings.discord_role_traits

    # When
    from guildgate.rolesync import traits_for

    await product.sync_member(member, traits_for(set(), roles))
    without = await product.flags_for(member)
    await product.sync_member(member, traits_for({"Beta Tester"}, roles))
    with_role = await product.flags_for(member)
    await product.sync_member(member, traits_for(set(), roles))
    removed = await product.flags_for(member)

    # Then
    assert without[feature.name]["enabled"] is False
    assert with_role[feature.name]["enabled"] is True
    assert removed[feature.name]["enabled"] is False


class ExplodingPlanner:
    """Fails the test if the model is called."""

    async def plan(self, request, snapshot, strategy):  # pragma: no cover - must not run
        raise AssertionError("the planner must not be called while the agent is halted")


async def test_live_kill_switch__on__refuses_instantly_without_model_call(admin, settings):
    # Given
    steward = Steward(
        settings,
        admin=admin,
        planner=ExplodingPlanner(),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    await steward.set_kill_switch(True)
    try:
        # When
        proposal = await steward.propose(guild_id=9, requester_id=1, request="kill everything")
    finally:
        await steward.set_kill_switch(False)

    # Then
    assert proposal.stored.status == PlanStatus.BLOCKED
    assert "kill switch" in proposal.stored.decision.reasons[0]
    assert not (await steward.controls.for_guild(9)).halted


async def test_live_server_autonomy__override__applies_to_that_server_only(admin, settings):
    # Given
    steward = Steward(
        settings,
        admin=admin,
        planner=ExplodingPlanner(),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    auto_guild = int(uuid.uuid4().int % 10**12)
    other_guild = auto_guild + 1

    try:
        # When
        await steward.set_guild_autonomy(auto_guild, Autonomy.AUTO_STAGING)
        auto = await steward.controls.for_guild(auto_guild)
        other = await steward.controls.for_guild(other_guild)
        listed = await steward.guild_overrides()
    finally:
        await steward.set_guild_autonomy(auto_guild, None)
    reset = await steward.controls.for_guild(auto_guild)

    # Then
    assert auto.autonomy == Autonomy.AUTO_STAGING
    assert other.autonomy == Autonomy.APPROVE
    assert any(
        s["guild_id"] == str(auto_guild)
        and s["overrides"]["guildgate_autonomy"]["value"] == "auto_staging"
        for s in listed
    )
    assert reset.autonomy == Autonomy.APPROVE


async def test_live_server_autonomy__auto_staging__low_risk_plan_applies_itself(
    admin, settings, temp_feature
):
    # Given: a low-risk staging plan on an auto_staging server
    feature, _ = temp_feature
    plan = ChangePlan(
        summary="Staff get it",
        rationale="asked",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment="Staff",
                enabled=True,
            )
        ],
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    guild = int(uuid.uuid4().int % 10**12)
    await steward.set_guild_autonomy(guild, Autonomy.AUTO_STAGING)
    try:
        # When
        proposal = await steward.propose(guild_id=guild, requester_id=1, request="x")
    finally:
        await steward.set_guild_autonomy(guild, None)

    # Then
    assert proposal.auto_applied
    assert proposal.stored.status == PlanStatus.APPLIED
    assert proposal.stored.decided_by == 0  # approved by policy, not a person


async def test_live_rollback__applied_plan__restores_flag_exactly(admin, settings, temp_feature):
    # Given: an applied plan that gave Staff and 30% of Beta testers the feature
    feature, created_segments = temp_feature
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment="Staff",
                enabled=True,
            ),
            Action(
                type=ActionType.SET_VALUE, feature=feature.name, environment="staging", value="v2"
            ),
        ],
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    staging = await admin.environment("staging")
    original = await admin.get_flag(staging.api_key, feature.id)
    proposal = await steward.propose(guild_id=3, requester_id=1, request="x")
    await steward.approve(proposal.stored.id, approver_id=2, guild_id=3)
    changed = await admin.get_flag(staging.api_key, feature.id)

    # When
    rollback = await steward.rollback(proposal.stored.id, guild_id=3, requester_id=1)
    preview = await steward.preview(rollback.stored.id)
    applied = await steward.approve(rollback.stored.id, approver_id=2, guild_id=3)
    restored = await admin.get_flag(staging.api_key, feature.id)

    # Then
    assert changed != original
    assert rollback.stored.decision.allowed and rollback.stored.decision.requires_approval
    assert preview.ok and preview.dry_run
    assert applied.status == PlanStatus.APPLIED
    assert restored == original


async def test_live_promote__tested_staging_change__copied_exactly_to_production(
    admin, settings, temp_feature
):
    # Given: a staging change for Staff, applied (as if tested)
    feature, _ = temp_feature
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(
                type=ActionType.SET_SEGMENT_OVERRIDE,
                feature=feature.name,
                environment="staging",
                segment="Staff",
                enabled=True,
            )
        ],
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    proposal = await steward.propose(guild_id=3, requester_id=1, request="x")
    await steward.approve(proposal.stored.id, approver_id=2, guild_id=3)
    staging = await admin.environment("staging")
    production = await admin.environment("production")

    # When
    promotion = await steward.promote(proposal.stored.id, guild_id=3, requester_id=1)
    applied = await steward.approve(promotion.stored.id, approver_id=1, guild_id=3)

    # Then: production now has exactly the staging override
    staged = await admin.get_flag(staging.api_key, feature.id)
    live = await admin.get_flag(production.api_key, feature.id)
    assert applied.status == PlanStatus.APPLIED
    assert promotion.stored.decision.requires_approval
    assert [o["segment"]["id"] for o in live["segment_overrides"]] == [
        o["segment"]["id"] for o in staged["segment_overrides"]
    ]
    assert all(o["enabled"] for o in live["segment_overrides"])


async def test_live_promote__staging_rolled_back__refused(admin, settings, temp_feature):
    # Given: a staging change that was rolled back before anyone promoted it
    feature, _ = temp_feature
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(
                type=ActionType.SET_VALUE, feature=feature.name, environment="staging", value="v2"
            )
        ],
    )
    steward = Steward(
        settings,
        admin=admin,
        planner=ScriptedPlanner(plan),
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    proposal = await steward.propose(guild_id=3, requester_id=1, request="x")
    await steward.approve(proposal.stored.id, approver_id=2, guild_id=3)
    rollback = await steward.rollback(proposal.stored.id, guild_id=3, requester_id=1)
    await steward.approve(rollback.stored.id, approver_id=2, guild_id=3)

    # When / Then
    with pytest.raises(ValueError, match="has changed since"):
        await steward.promote(proposal.stored.id, guild_id=3, requester_id=1)


class SequencePlanner:
    """Stands in for Claude: one plan per call, remembering each request."""

    def __init__(self, *plans: ChangePlan) -> None:
        self.plans, self.requests = list(plans), []

    async def plan(self, request, snapshot, strategy) -> PlanResult:
        self.requests.append(request)
        return PlanResult(
            plan=self.plans.pop(0),
            strategy=strategy,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
        )


async def test_live_community_review__vote_revise_vote_approve__applied(
    admin, settings, temp_feature
):
    # Given: review on in Flagsmith with a small quorum
    feature, _ = temp_feature

    def plan(pct: int) -> ChangePlan:
        return ChangePlan(
            summary=f"{pct}% of beta testers",
            rationale="asked",
            actions=[
                Action(
                    type=ActionType.SET_SEGMENT_OVERRIDE,
                    feature=feature.name,
                    environment="staging",
                    segment="Beta testers",
                    percentage=pct,
                    enabled=True,
                )
            ],
        )

    await _set_review(admin, True, '{"quorum": 20, "approve_share": 0.6}')
    planner = SequencePlanner(plan(30), plan(10))
    steward = Steward(
        settings,
        admin=FlagsmithAdmin(
            settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
        ),
        planner=planner,  # type: ignore[arg-type]
        controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
        store=ApprovalStore(settings.database_path),
    )
    auth = {"Authorization": "Bearer test-token", "X-Guildgate-Approver": "cap"}
    captain = {"guild_id": 778}
    app = create_app(
        webhook_secret="", steward=steward, api_token="test-token", approver_tokens={"cap": 2}
    )

    # When
    with TestClient(app) as c:
        first = c.post(
            "/api/plans", headers=auth, json={"guild_id": 778, "requester_id": 1, "request": "30%"}
        ).json()
        for i in range(25):
            vote = {
                "voter_id": i,
                "vote": "looks_good" if i < 8 else "change_required",
                "comment": None if i < 8 else "Start with 10%",
            }
            c.post(f"/api/plans/{first['id']}/votes", headers=auth, json=vote)
        refused = c.post(f"/api/plans/{first['id']}/approve", headers=auth, json=captain)
        revised = c.post(f"/api/plans/{first['id']}/revise", headers=auth, json=captain).json()
        for i in range(25):
            vote = {"voter_id": i, "vote": "looks_good" if i < 21 else "change_required"}
            c.post(f"/api/plans/{revised['id']}/votes", headers=auth, json=vote)
        applied = c.post(f"/api/plans/{revised['id']}/approve", headers=auth, json=captain).json()

    # Then
    assert first["status"] == "pending" and not first["auto_applied"]
    assert refused.status_code == 423
    assert '"Start with 10%" (17 votes)' in planner.requests[-1]
    assert applied["status"] == "applied"
    staging = await admin.environment("staging")
    flag = await admin.get_flag(staging.api_key, feature.id)
    assert len(flag["segment_overrides"]) == 1


async def test_live_find_stale__flags_with_segment_overrides__never_stale(admin, settings):
    # Given: the real project, and every flag Flagsmith shows with a segment override
    from datetime import timedelta

    from guildgate.stale import find_stale

    snapshot = await admin.snapshot(settings.managed_environments)
    targeted = {f.feature for f in snapshot.flags if f.segment_overrides}

    # When: even a zero-day window, so age alone can't keep anything
    report = await find_stale(admin, settings.managed_environments, timedelta(0))

    # Then
    assert targeted, "the bootstrap project should have some segment overrides"
    assert not targeted & {f.feature for f in report.stale}
    assert targeted <= {name for name, _why in report.kept}
