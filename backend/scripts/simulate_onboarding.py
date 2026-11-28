"""Simulated member onboarding for the Track 01 quest experiment (synthetic users).

Every simulated member is a Claude persona (a mix of experience, motivation, time and
device, drawn from a fixed seed). Each one:

1. becomes a Flagsmith identity ``discord:<id>`` and is assigned a variant of
   ``quest_onboarding`` by Flagsmith Experimentation, through ``QuestExperiment``, the
   exact class the Discord bot uses (so the ``$flag_exposure`` is real);
2. is shown the *exact* card text the bot would post for that variant (from
   ``guildgate.bot.quest_ui``): the checklist, or the guided quest one step at a time;
3. decides, in character, whether to press the button or leave. Nothing in the prompt
   mentions an experiment, a variant or which design is expected to win;
4. on finishing, ``first_quest_completed`` is sent to Flagsmith, once per member.

No completion rate is hard-coded: the effect, if any, comes from how the personas react
to the two cards. These are synthetic users, not people, and the result says so.

It runs in its own environment (``onboarding-sim``), so it never mixes with real Discord
members in ``staging``. The experiment is left running for the results screen.

    uv run python scripts/simulate_onboarding.py --members 120
    uv run python scripts/simulate_onboarding.py --members 4 --dry  # no Flagsmith, 4 calls
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from guildgate.bootstrap import enable_planner_strategy
from guildgate.bot import quest_ui
from guildgate.config import get_settings
from guildgate.experiment_setup import MEMBER, ExperimentSetup
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError
from guildgate.quest import QUEST_FLAG, STEPS, Assignment, QuestExperiment, QuestProgress
from guildgate.quest import QuestVariant as V

ENV = "onboarding-sim"
MODEL = "claude-haiku-5-5"
ID_BASE = 9_100_000_000_000_000  # far from real Discord snowflakes in this server

EXPERIENCE = ["first time on Discord", "uses Discord daily", "moderates other servers"]
MOTIVATION = [
    "joined to ask one quick question and leave",
    "curious about the product, browsing",
    "a fan who wants to get involved",
    "invited by a friend, not sure why they're here",
    "wants beta access to new features",
]
TIME = ["has 30 seconds", "has about two minutes", "has plenty of time"]
DEVICE = ["on a phone", "on a laptop"]
MOOD = ["impatient", "relaxed", "sceptical of bots", "eager to help"]

SYSTEM = """\
You are role-playing one member of a Discord community, deciding what to do with a
message in front of you. Stay in character: act the way this person would really act
right now, given their time, mood and reason for being here. Many real people ignore
onboarding messages; many others follow them. Choosing "do" means you actually go and do
what the message asks (it takes the effort it describes) and then press its button;
"leave" means you skip it and move on. Answer briefly."""


class Choice(BaseModel):
    action: Literal["do", "leave"] = Field(
        description="'do' what it asks, then press its button; or 'leave' it and move on."
    )
    reason: str = Field(description="One short sentence, in character.")


@dataclass(frozen=True)
class Persona:
    member_id: int
    text: str


def personas(n: int, seed: int) -> list[Persona]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        parts = [rng.choice(x) for x in (EXPERIENCE, MOTIVATION, TIME, DEVICE, MOOD)]
        text = f"Someone who is {parts[0]}, {parts[1]}; {parts[2]}, {parts[3]}, {parts[4]}."
        out.append(Persona(ID_BASE + seed * 10_000 + i, text))
    return out


def card_text(embed, view) -> tuple[str, str]:
    """What a member sees: the embed's title and text, and the button label."""
    button = next(iter(view.children)).label
    body = f"**{embed.title}**\n{embed.description or ''}"
    if embed.footer and embed.footer.text:
        body += f"\n_{embed.footer.text}_"
    return body, button


class Member:
    def __init__(self, client: anthropic.AsyncAnthropic, persona: Persona) -> None:
        self.client = client
        self.persona = persona
        self.history: list[str] = []
        self.calls = 0
        self.tokens = 0

    async def decide(self, body: str, button: str) -> Choice:
        context = "\n".join(self.history[-4:])
        prompt = (
            f"Who you are: {self.persona.text}\n"
            f"You just joined a product's Discord server.\n"
            + (f"What you've done so far:\n{context}\n" if context else "")
            + f"\nThe bot shows you this:\n---\n{body}\n---\n"
            f'Its only button is: "{button}". Do you do it, or leave?'
        )
        choice = None
        for _attempt in range(2):  # a missing structured answer is retried once
            response = await self.client.beta.messages.parse(
                model=MODEL,
                max_tokens=300,
                system=SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                output_format=Choice,
            )
            self.calls += 1
            self.tokens += response.usage.input_tokens + response.usage.output_tokens
            choice = response.parsed_output
            if choice is not None:
                break
        choice = choice or Choice(action="leave", reason="(no answer)")
        self.history.append(f'- Saw "{body.splitlines()[0]}" -> {choice.action}')
        return choice


async def journey(member: Member, assignment: Assignment) -> tuple[bool, int, str]:
    """Run one member through their card(s). Returns (completed, steps done, last reason)."""
    if assignment.variant == V.CHECKLIST:
        choice = await member.decide(*card_text(*quest_ui.checklist_card(assignment)))
        done = choice.action == "do"
        return done, len(STEPS) if done else 0, choice.reason
    reason = ""
    for step in range(len(STEPS)):
        choice = await member.decide(*card_text(*quest_ui.guided_card(assignment, step)))
        reason = choice.reason
        if choice.action != "do":
            return False, step, reason
    return True, len(STEPS), reason


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key or None, max_retries=6)
    people = personas(args.members, args.seed)
    rng = random.Random(args.seed)

    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    quest: QuestExperiment | None = None
    setup: ExperimentSetup | None = None
    if not args.dry:
        try:
            env = await admin.environment(ENV)
        except FlagsmithError:
            await admin._request(
                "POST", "/api/v1/environments/", json={"name": ENV, "project": admin.project_id}
            )
            admin._environments = None
            env = await admin.environment(ENV)
        await enable_planner_strategy(admin, [env.api_key], feature_name=QUEST_FLAG)
        setup = ExperimentSetup(admin, ENV, MEMBER)
        await setup.setup()
        print("experiment:", (await setup.start())["status"], "in", ENV)
        progress = QuestProgress(str(Path(tempfile.gettempdir()) / f"{ENV}-{args.seed}.sqlite3"))
        quest = QuestExperiment(env.api_key, settings.flagsmith_url, progress)

    semaphore = asyncio.Semaphore(args.concurrency)
    rows: list[dict] = []

    async def one(persona: Persona) -> None:
        async with semaphore:
            if quest is not None:
                assignment = await quest.start(persona.member_id, "")
            else:
                assignment = Assignment(rng.choice([V.CHECKLIST, V.GUIDED]), False)
            member = Member(client, persona)
            try:
                completed, steps, reason = await journey(member, assignment)
            except anthropic.APIError as exc:
                # The exposure is already recorded: count a failed call as "did not finish"
                # rather than dropping the member, so failures can't flatter either arm.
                completed, steps, reason = False, 0, f"(model error: {exc.__class__.__name__})"
            if completed and quest is not None:
                await quest.complete(persona.member_id, excluded=False)
            rows.append(
                {
                    "member": persona.member_id,
                    "persona": persona.text,
                    "variant": assignment.variant.value,
                    "steps_done": steps,
                    "completed": completed,
                    "model_calls": member.calls,
                    "tokens": member.tokens,
                    "last_reason": reason,
                }
            )
            mark = "DONE" if completed else f"left@{steps}"
            print(f"{mark:7} {assignment.variant.value:9} {persona.text[:70]}")

    try:
        await asyncio.gather(*(one(p) for p in people))
    finally:
        if quest is not None:
            quest.close()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: r["member"]))

    summary: dict[str, dict[str, int]] = {}
    for row in rows:
        s = summary.setdefault(row["variant"], {"exposed": 0, "completed": 0, "steps": 0})
        s["exposed"] += 1
        s["completed"] += int(row["completed"])
        s["steps"] += row["steps_done"]
    print("\nlocal:", json.dumps(summary))
    print(
        f"tokens: {sum(r['tokens'] for r in rows):,} over {sum(r['model_calls'] for r in rows)} calls"
    )
    print(f"wrote {out}")

    if setup is not None:
        await asyncio.sleep(5)
        try:
            await setup.refresh()
            print("asked Flagsmith to recompute; read it with:")
            print(
                f"  python -m guildgate.experiment_setup status --preset member --environment {ENV}"
            )
        except FlagsmithError as exc:
            print(f"refresh later ({str(exc)[:80]})")
    await admin.aclose()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--members", type=int, default=120)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--out", default="results/onboarding_sim.csv")
    parser.add_argument("--dry", action="store_true", help="no Flagsmith; random variant")
    raise SystemExit(asyncio.run(main(parser.parse_args())))
