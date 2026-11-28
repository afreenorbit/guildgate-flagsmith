import json
from types import SimpleNamespace

import pytest

from guildgate.agent_controls import AgentControls, Autonomy, PlannerStrategy
from guildgate.bot import quest_ui
from guildgate.bot.client import ROLLBACK_COMMAND, GuildgateBot
from guildgate.doctor import Check, render
from guildgate.executor import rollback_actions
from guildgate.models import Action, ActionResult, ActionType, ChangePlan, Receipt, RiskLevel
from guildgate.policy import evaluate
from guildgate.quest import Assignment, QuestProgress, QuestVariant, is_excluded, parse_variant

ENVS = dict(managed_environments=["staging", "production"], protected_environments=["production"])
BEFORE = {
    "environment_default": {"enabled": False, "value": None},
    "segment_overrides": [],
}


def controls(**kw) -> AgentControls:
    base = dict(
        halted=False,
        autonomy=Autonomy.APPROVE,
        allowed_actions=frozenset(),
        planner_strategy=PlannerStrategy.LIVE_STATE,
    )
    return AgentControls(**{**base, **kw})


# --- rollback -----------------------------------------------------------------------


def test_rollback_actions__same_flag_twice__restores_earliest_state_once():
    # Given: a plan that changed new_onboarding twice and created a segment
    later = {
        **BEFORE,
        "segment_overrides": [
            {"segment": {"id": 5}, "enabled": True, "priority": 0, "value": None}
        ],
    }
    receipt = Receipt(
        plan_id="p",
        dry_run=False,
        results=[
            ActionResult(action=Action(type=ActionType.CREATE_SEGMENT, segment="VIP"), ok=True),
            ActionResult(
                action=Action(
                    type=ActionType.SET_SEGMENT_OVERRIDE,
                    feature="f",
                    environment="staging",
                    segment="VIP",
                ),
                ok=True,
                before=BEFORE,
                after=later,
            ),
            ActionResult(
                action=Action(
                    type=ActionType.SET_ENABLED, feature="f", environment="staging", enabled=True
                ),
                ok=True,
                before=later,
                after=later,
            ),
        ],
    )

    # When
    actions = rollback_actions(receipt)

    # Then
    assert len(actions) == 1
    assert actions[0].type == ActionType.RESTORE_FLAG
    assert json.loads(actions[0].value)["segment_overrides"] == []


def test_policy__restore_flag_from_planner__blocked():
    # Given: a model-proposed restore (not built by Guildgate's rollback)
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(type=ActionType.RESTORE_FLAG, feature="f", environment="staging", value="{}")
        ],
    )

    # When
    decision = evaluate(plan, controls(allowed_actions=frozenset(ActionType)), **ENVS)

    # Then
    assert not decision.allowed
    assert "rollback" in decision.reasons[0]


def test_policy__rollback__allowed_needs_approval_even_on_auto_staging():
    # Given
    plan = ChangePlan(
        summary="s",
        rationale="r",
        actions=[
            Action(type=ActionType.RESTORE_FLAG, feature="f", environment="staging", value="{}")
        ],
    )

    # When
    decision = evaluate(plan, controls(autonomy=Autonomy.AUTO_STAGING), rollback=True, **ENVS)

    # Then
    assert decision.allowed
    assert decision.risk == RiskLevel.MEDIUM
    assert decision.requires_approval


@pytest.mark.parametrize(
    "text, plan_id",
    [
        ("rollback 6618457e", "6618457e"),
        ("roll back plan 6618457e", "6618457e"),
        ("undo 2c6afd93", "2c6afd93"),
    ],
)
def test_rollback_command__variants__parsed(text, plan_id):
    assert ROLLBACK_COMMAND.match(text)["id"] == plan_id


# --- member experiment ------------------------------------------------------------------


def test_is_excluded__captain_and_bot__excluded_member_counts():
    assert is_excluded({"Release Captain", "Staff"}, False, ["Release Captain"]).startswith(
        "excluded role"
    )
    assert is_excluded(set(), True, ["Release Captain"]) == "bot account"
    assert is_excluded({"Beta Tester"}, False, ["Release Captain"]) == ""


def test_parse_variant__unknown__falls_back_to_control():
    assert parse_variant("guided") == QuestVariant.GUIDED
    assert parse_variant(None) == QuestVariant.CHECKLIST


def test_quest_progress__complete_twice__counts_once_and_excludes_team(tmp_path):
    # Given
    progress = QuestProgress(str(tmp_path / "q.sqlite3"))
    progress.exposed(1, Assignment(QuestVariant.GUIDED, False))
    progress.exposed(2, Assignment(QuestVariant.CHECKLIST, False))
    progress.exposed(3, Assignment(QuestVariant.GUIDED, True, "excluded role"))
    progress.exposed(1, Assignment(QuestVariant.CHECKLIST, False))  # second view: ignored

    # When
    first, again = progress.complete(1), progress.complete(1)
    progress.complete(3)

    # Then
    assert (first, again) == (True, False)
    assert progress.summary() == {
        "checklist": {"exposed": 1, "completed": 0},
        "guided": {"exposed": 1, "completed": 1},
    }


def test_quest_cards__both_variants__render_with_right_buttons():
    # Given
    counted = Assignment(QuestVariant.GUIDED, False)
    preview = Assignment(QuestVariant.CHECKLIST, True, "excluded role: Release Captain")

    # When
    g0, v0 = quest_ui.first_card(counted)
    g2, v2 = quest_ui.guided_card(counted, 2)
    c, vc = quest_ui.first_card(preview)
    w, vw = quest_ui.welcome_post()

    # Then
    assert g0.title.startswith("Step 1 of 3") and v0.children[0].custom_id == f"{quest_ui.NEXT}1"
    assert v2.children[0].custom_id == quest_ui.DONE and "Claim" in v2.children[0].label
    assert c.title == "Your first quest" and "not counted" in c.footer.text
    assert vw.children[0].custom_id == quest_ui.START and vw.timeout is None


# --- doctor + guild lock --------------------------------------------------------------------


def test_doctor_render__failures_listed_with_fixes():
    # Given
    checks = [
        Check(True, "Flagsmith reachable", "ok"),
        Check(False, "Roles", "missing: Staff", "Run `@guildgate setup`."),
        Check(False, "Webhook", "none", "Run bootstrap.", warn=True),
    ]

    # When
    text = render(checks)

    # Then
    assert "[FAIL] Roles: missing: Staff" in text and "fix: Run `@guildgate setup`." in text
    assert "[WARN] Webhook" in text
    assert text.endswith("2/3 checks passed - 1 to fix")


def test_bot__other_server__ignored():
    # Given
    steward = SimpleNamespace(
        settings=SimpleNamespace(discord_approver_role="Release Captain", discord_guild_id=111)
    )
    bot = GuildgateBot(steward)

    # When / Then
    assert bot._allowed_guild(SimpleNamespace(id=111))
    assert not bot._allowed_guild(SimpleNamespace(id=222))
    assert not bot._allowed_guild(None)


class _RateLimited(Exception):
    status_code = 429


class APITimeoutError(Exception):
    pass


@pytest.mark.parametrize(
    "exc, expected",
    [
        (_RateLimited("429 Too Many Requests: tokens per minute"), "rate-limited"),
        (APITimeoutError("read timed out"), "couldn't reach the model"),
        (RuntimeError("boom secret-ish detail"), "check the logs"),
    ],
)
def test_planning_error_message__failure_kind__friendly_and_no_raw_detail(exc, expected):
    # Given / When
    from guildgate.bot.client import planning_error_message

    message = planning_error_message(exc)

    # Then
    assert expected in message
    assert "Nothing was changed" in message or "nothing was changed" in message
    assert str(exc) not in message
