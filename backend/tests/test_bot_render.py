"""Render everything the bot sends to Discord, without connecting to Discord.

Catches embed-building bugs (bad field values, over-long fields) before the live demo.
"""

from types import SimpleNamespace

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy
from guildgate.approvals import ApprovalStore, PlanStatus
from guildgate.bot.client import APPROVE, PREVIEW, REJECT, GuildgateBot, plan_buttons
from guildgate.bot.embeds import controls_embed, describe, plan_embed, receipt_embed
from guildgate.models import (
    Action,
    ActionResult,
    ActionType,
    ChangePlan,
    PolicyDecision,
    Receipt,
    RiskLevel,
    TraitCondition,
)

ALL_ACTIONS = [
    Action(type=ActionType.SET_ENABLED, feature="dark_mode", environment="staging", enabled=True),
    Action(type=ActionType.SET_VALUE, feature="pricing_banner", environment="staging", value="hi"),
    Action(
        type=ActionType.SET_SEGMENT_OVERRIDE,
        feature="new_onboarding",
        environment="staging",
        segment="Beta testers",
        percentage=20,
    ),
    Action(
        type=ActionType.REMOVE_SEGMENT_OVERRIDE,
        feature="new_onboarding",
        environment="staging",
        segment="Beta testers (20%)",
    ),
    Action(
        type=ActionType.CREATE_SEGMENT,
        segment="VIP",
        conditions=[TraitCondition(trait="vip", value="true")],
    ),
    Action(type=ActionType.KILL_SWITCH, feature="checkout_v2", environment="production"),
]


def stored_plan(tmp_path, **decision):
    store = ApprovalStore(str(tmp_path / "db.sqlite3"))
    return store, store.create(
        guild_id=1,
        requester_id=2,
        request="r",
        plan=ChangePlan(summary="x" * 300, rationale="because", actions=ALL_ACTIONS),
        decision=PolicyDecision(
            risk=RiskLevel.HIGH,
            requires_approval=True,
            allowed=True,
            reasons=["touches production"] * 3,
            **decision,
        ),
    )


def test_describe__every_action_type__has_readable_text():
    # Given / When
    lines = [describe(a) for a in ALL_ACTIONS]

    # Then
    assert "20% of **Beta testers**" in lines[2]
    assert lines[5].startswith("**KILL**")
    assert all(line for line in lines)


def test_plan_embed__long_plan__within_discord_limits(tmp_path):
    # Given
    _, stored = stored_plan(tmp_path)
    controls = AgentControls(
        False, Autonomy.APPROVE, frozenset(ActionType), PlannerStrategy.LIVE_STATE
    )

    # When
    embed = plan_embed(stored, controls)

    # Then
    assert len(embed.title) <= 256 and embed.title.startswith("Plan")
    assert all(len(f.value) <= 1024 for f in embed.fields)
    assert {f.name for f in embed.fields} >= {"Changes", "Risk", "Status", "Policy"}


def test_receipt_and_controls_embeds__render(tmp_path):
    # Given
    store, stored = stored_plan(tmp_path)
    receipt = Receipt(
        plan_id=stored.id,
        dry_run=False,
        results=[ActionResult(action=a, ok=True) for a in ALL_ACTIONS[:-1]]
        + [ActionResult(action=ALL_ACTIONS[-1], ok=False, error="403")],
    )
    store.decide(stored.id, PlanStatus.APPROVED, 3)
    store.record_receipt(stored.id, receipt)
    updated = store.get(stored.id)

    # When
    r = receipt_embed(updated, receipt)
    c = controls_embed(
        AgentControls(True, Autonomy.SUGGEST, frozenset(), PlannerStrategy.STALE_CATALOGUE),
        store.recent(1),
    )

    # Then
    assert r.title.startswith("Failed")
    assert "403" in r.fields[-1].value
    assert c.fields[0].value == "ON - halted"


def test_dry_run_embed__shows_preview_without_approval(tmp_path):
    _, stored = stored_plan(tmp_path)
    receipt = Receipt(
        plan_id=stored.id,
        dry_run=True,
        results=[ActionResult(action=ALL_ACTIONS[0], ok=True)],
    )

    embed = receipt_embed(stored, receipt)

    assert embed.title == f"Dry run: plan {stored.id}"
    assert embed.fields[0].value == "would apply"
    assert embed.footer.text == "Preview only - no changes applied"


def test_plan_buttons__ids_carry_plan_id_and_survive_restart():
    # Given / When
    view = plan_buttons("abc123", enabled=True)

    # Then
    assert view.timeout is None
    assert [b.custom_id for b in view.children] == [
        f"{APPROVE}abc123",
        f"{PREVIEW}abc123",
        f"{REJECT}abc123",
    ]


def test_bot__constructs_with_members_intent_only():
    # Given
    steward = SimpleNamespace(settings=SimpleNamespace(discord_approver_role="Release Captain"))

    # When
    bot = GuildgateBot(steward)

    # Then
    assert bot.intents.members is True
    assert bot.intents.message_content is False
