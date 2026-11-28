"""How plans, receipts and flag changes look in Discord."""

from __future__ import annotations

import discord

from guildgate.agent_controls import AgentControls
from guildgate.approvals import PlanStatus, StoredPlan
from guildgate.mcp_server import AGENT_REQUESTER_ID
from guildgate.models import Action, ActionType, Receipt, RiskLevel
from guildgate.review import Tally

RISK_COLOURS = {
    RiskLevel.LOW: discord.Colour.green(),
    RiskLevel.MEDIUM: discord.Colour.gold(),
    RiskLevel.HIGH: discord.Colour.red(),
}


def clip(text: str, limit: int) -> str:
    """Discord rejects embeds over its limits (title 256, description 4096, field 1024)."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe(action: Action) -> str:
    env = f"`{action.environment}`" if action.environment else ""
    match action.type:
        case ActionType.SET_ENABLED:
            state = "ON" if action.enabled else "OFF"
            return f"Turn `{action.feature}` **{state}** for everyone in {env}"
        case ActionType.SET_VALUE:
            return f"Set `{action.feature}` value to `{action.value}` in {env}"
        case ActionType.SET_SEGMENT_OVERRIDE:
            share = f"{action.percentage}% of " if action.percentage is not None else ""
            state = "OFF" if action.enabled is False else "ON"
            return f"Turn `{action.feature}` **{state}** for {share}**{action.segment}** in {env}"
        case ActionType.REMOVE_SEGMENT_OVERRIDE:
            return f"Remove `{action.feature}` override for **{action.segment}** in {env}"
        case ActionType.CREATE_SEGMENT:
            rules = ", ".join(f"{c.trait} {c.operator} {c.value}" for c in action.conditions)
            return f"Create segment **{action.segment}** ({rules})"
        case ActionType.KILL_SWITCH:
            return f"**KILL** `{action.feature}` in {env} (default and all overrides off)"
        case ActionType.ARCHIVE_FEATURE:
            return f"**Archive** `{action.feature}` (every environment; still served, reversible)"
        case ActionType.UNARCHIVE_FEATURE:
            return f"Un-archive `{action.feature}`"
        case ActionType.RESTORE_FLAG:
            return f"Restore `{action.feature}` in {env} to its state before the plan"
    return action.type.value


def plan_embed(
    stored: StoredPlan, controls: AgentControls | None = None, review: Tally | None = None
) -> discord.Embed:
    decision = stored.decision
    embed = discord.Embed(
        title=clip(f"Plan {stored.id}: {stored.plan.summary}", 256),
        description=clip(stored.plan.rationale, 4096),
        colour=RISK_COLOURS[decision.risk],
    )
    if stored.plan.actions:
        embed.add_field(
            name="Changes",
            value="\n".join(f"{i}. {describe(a)}" for i, a in enumerate(stored.plan.actions, 1))[
                :1024
            ],
            inline=False,
        )
    if stored.plan.clarification_needed:
        embed.add_field(name="Question", value=stored.plan.clarification_needed, inline=False)
    embed.add_field(name="Risk", value=decision.risk.value.upper())
    embed.add_field(name="Status", value=stored.status.value)
    if controls:
        embed.add_field(name="Autonomy", value=controls.autonomy.value)
    if decision.reasons:
        embed.add_field(
            name="Policy", value="\n".join(f"- {r}" for r in decision.reasons)[:1024], inline=False
        )
    if review is not None:
        lines = [review.line()]
        lines += [f'- "{clip(text, 120)}" x{n}' for text, n in review.feedback[:3]]
        embed.add_field(name="Community review", value=clip("\n".join(lines), 1024), inline=False)
    who = (
        "an AI agent (MCP)"
        if stored.requester_id == AGENT_REQUESTER_ID
        else f"user {stored.requester_id}"
    )
    embed.set_footer(text=f"Requested by {who}")
    return embed


def receipt_embed(
    stored: StoredPlan, receipt: Receipt, *, ready_to_test_in: str | None = None
) -> discord.Embed:
    """`ready_to_test_in`: the plan is live in that (staging) environment and can be promoted."""
    ok = receipt.ok if receipt.dry_run else receipt.ok and stored.status == PlanStatus.APPLIED
    if receipt.dry_run:
        outcome = "Dry run" if ok else "Dry run failed"
    elif not ok:
        outcome = "Failed"
    elif ready_to_test_in:
        outcome = f"Done in {ready_to_test_in}"
    elif stored.request.startswith("promote "):
        outcome = "Promoted"
    else:
        outcome = "Applied"
    embed = discord.Embed(
        title=f"{outcome}: plan {stored.id}",
        description=stored.plan.summary,
        colour=discord.Colour.green() if ok else discord.Colour.red(),
    )
    for i, result in enumerate(receipt.results, 1):
        if result.ok:
            status = "would apply" if receipt.dry_run else "done"
        else:
            status = f"failed: {result.error}"
        embed.add_field(
            name=f"{i}. {describe(result.action)}"[:256], value=status[:1024], inline=False
        )
    if ok and ready_to_test_in and not receipt.dry_run:
        embed.add_field(
            name="Ready to test",
            value=(
                f"It's live in **{ready_to_test_in}** only. Try it there, then "
                "**Promote to production** or **Roll back**."
            ),
            inline=False,
        )
    if receipt.dry_run:
        embed.set_footer(text="Preview only - no changes applied")
    else:
        approver = "policy (auto)" if stored.decided_by == 0 else f"user {stored.decided_by}"
        embed.set_footer(text=f"Approved by {approver}")
    return embed


def controls_embed(controls: AgentControls, recent: list[dict]) -> discord.Embed:
    embed = discord.Embed(
        title="Guildgate status",
        colour=discord.Colour.red() if controls.halted else discord.Colour.blurple(),
    )
    embed.add_field(name="Kill switch", value="ON - halted" if controls.halted else "off")
    embed.add_field(name="Autonomy", value=controls.autonomy.value)
    embed.add_field(name="Planner", value=controls.planner_strategy.value)
    embed.add_field(
        name="Allowed actions",
        value=", ".join(sorted(a.value for a in controls.allowed_actions)) or "none",
        inline=False,
    )
    if recent:
        embed.add_field(
            name="Recent plans",
            value="\n".join(f"`{r['id']}` {r['status']}: {r['request'][:60]}" for r in recent),
            inline=False,
        )
    embed.set_footer(text="All of the above are Flagsmith flags in the control environment.")
    return embed


def changes_embed(summary: str, count: int) -> discord.Embed:
    """Answer to "what changed in prod today?" - built from Flagsmith webhooks."""
    title, _, body = summary.partition("\n")
    embed = discord.Embed(
        title=clip(title, 256),
        description=clip(body or "Nothing to report.", 4096),
        colour=discord.Colour.blurple() if count else discord.Colour.light_grey(),
    )
    embed.set_footer(
        text="From Flagsmith environment webhooks (dashboard, API and Guildgate changes)"
    )
    return embed
