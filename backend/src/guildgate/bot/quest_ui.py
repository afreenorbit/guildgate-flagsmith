"""Discord UI for the member experiment: welcome post, the two variants, completion."""

from __future__ import annotations

import discord

from guildgate.quest import STEPS, Assignment, QuestVariant

START = "gg:quest:start"
NEXT = "gg:quest:next:"  # + step index
DONE = "gg:quest:done"

QUEST_COLOUR = discord.Colour.from_str("#e8590c")


def welcome_post() -> tuple[discord.Embed, discord.ui.View]:
    embed = discord.Embed(
        title="New here? Start your first quest",
        description=(
            "Three small things to get you settled in, about two minutes.\n"
            "Finish them to earn your first **60 XP** in Questboard."
        ),
        colour=QUEST_COLOUR,
    )
    embed.set_footer(text="Powered by Guildgate · the quest you see is chosen by Flagsmith")
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="Start my first quest",
            emoji="🧭",
            style=discord.ButtonStyle.success,
            custom_id=START,
        )
    )
    return embed, view


def _footer(embed: discord.Embed, assignment: Assignment) -> discord.Embed:
    if assignment.excluded:
        embed.set_footer(
            text=f"Preview: {assignment.reason}. Your clicks are not counted in the experiment."
        )
    else:
        embed.set_footer(text="Thanks for helping us test this - you'll only see it once.")
    return embed


def checklist_card(assignment: Assignment) -> tuple[discord.Embed, discord.ui.View]:
    """Control: everything at once."""
    lines = "\n".join(f"☐ **{title}** - {text}" for title, text in STEPS)
    embed = discord.Embed(title="Your first quest", description=lines, colour=QUEST_COLOUR)
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="I've done all three", style=discord.ButtonStyle.primary, custom_id=DONE
        )
    )
    return _footer(embed, assignment), view


def guided_card(assignment: Assignment, step: int) -> tuple[discord.Embed, discord.ui.View]:
    """Treatment: one step at a time, with progress."""
    title, text = STEPS[step]
    bar = "".join("🟧" if i <= step else "⬛" for i in range(len(STEPS)))
    embed = discord.Embed(
        title=f"Step {step + 1} of {len(STEPS)} · {title}",
        description=f"{bar}\n\n{text}",
        colour=QUEST_COLOUR,
    )
    view = discord.ui.View(timeout=None)
    last = step == len(STEPS) - 1
    view.add_item(
        discord.ui.Button(
            label="Claim 60 XP" if last else "Done, next step",
            emoji="🏆" if last else "➡️",
            style=discord.ButtonStyle.success if last else discord.ButtonStyle.primary,
            custom_id=DONE if last else f"{NEXT}{step + 1}",
        )
    )
    return _footer(embed, assignment), view


def first_card(assignment: Assignment) -> tuple[discord.Embed, discord.ui.View]:
    if assignment.variant == QuestVariant.GUIDED:
        return guided_card(assignment, 0)
    return checklist_card(assignment)


def completed_card(first_time: bool) -> discord.Embed:
    return discord.Embed(
        title="Quest complete! +60 XP" if first_time else "You've already finished this quest",
        description="Welcome aboard. Your XP shows up in Questboard."
        if first_time
        else "Nice to see you again.",
        colour=discord.Colour.green(),
    )
