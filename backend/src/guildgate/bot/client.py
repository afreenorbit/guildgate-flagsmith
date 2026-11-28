"""The Discord bot: mention it with a request, approve with a button.

Commands (mention the bot first):
    status | help                      agent controls and recent plans
    <anything else>                    a change request -> plan card with buttons
    what changed in prod today?        change log (from Flagsmith webhooks)
    which flags are stale? (in 30 days) propose archiving untouched flags (no AI; needs approval)
    promote <plan id>                  propose the tested staging change for production (also a button)
    rollback <plan id>                 propose undoing an applied plan (also a button)
    autonomy suggest|approve|auto_staging|reset     per-server autonomy (captains)
    post quest                         post the member experiment's welcome card (captains)
    doctor                             check the installation (captains)
    setup                              create missing roles and #audit (captains)
"""

from __future__ import annotations

import asyncio
import logging
import re

import discord

from guildgate.agent_controls import Autonomy
from guildgate.approvals import PlanStatus
from guildgate.bot import quest_ui
from guildgate.bot.embeds import changes_embed, controls_embed, plan_embed, receipt_embed
from guildgate.changelog import ChangeLog, parse_audit_query, summarise
from guildgate.mcp_server import AGENT_REQUESTER_ID
from guildgate.models import RiskLevel
from guildgate.quest import QuestExperiment, QuestVariant, is_excluded
from guildgate.review import Verdict, Vote
from guildgate.rolesync import ProductFlags, traits_for
from guildgate.stale import parse_stale_query
from guildgate.steward import Proposal, Steward, is_promotable, needs_review

log = logging.getLogger("guildgate.bot")

APPROVE = "gg:approve:"
REJECT = "gg:reject:"
PREVIEW = "gg:preview:"
ROLLBACK = "gg:rollback:"
PROMOTE = "gg:promote:"
VOTE_GOOD = "gg:vote:good:"
VOTE_CHANGE = "gg:vote:change:"
REVISE = "gg:revise:"
AUTONOMY_COMMAND = re.compile(
    r"^\s*(?:set\s+)?autonomy\s+(?:to\s+)?(?P<level>suggest|approve|auto_staging|reset|default)\s*$",
    re.IGNORECASE,
)
PROMOTE_COMMAND = re.compile(
    r"^\s*(?:promote|ship)\s+(?:plan\s+)?(?P<id>[0-9a-f]{8})(?:\s+to\s+prod(?:uction)?)?\s*$",
    re.IGNORECASE,
)
ROLLBACK_COMMAND = re.compile(
    r"^\s*(?:roll\s*back|undo|revert)\s+(?:plan\s+)?(?P<id>[0-9a-f]{8})\s*$", re.IGNORECASE
)
HELP = (
    "**Ask me to change a flag**, e.g. `roll out new_onboarding to 20% of beta testers in staging`.\n"
    "`status` · `what changed in prod today?` · `which flags are stale?` · "
    "`promote <plan id>` · `rollback <plan id>`\n"
    "Release Captains: `autonomy suggest|approve|auto_staging|reset` · `post quest` · "
    "`doctor` · `setup`"
)


def plan_buttons(plan_id: str, *, enabled: bool, review: Verdict | None = None) -> discord.ui.View:
    """Buttons carry the plan id in their custom_id, so they keep working after a restart.

    With community review on (`review` is the current verdict), a first row lets any
    member vote, and captains get "Revise with AI" once the community asks for changes.
    Approve stays disabled until the community says it looks good.
    """
    view = discord.ui.View(timeout=None)
    if review is not None:
        view.add_item(
            discord.ui.Button(
                label="Looks good",
                emoji="\N{THUMBS UP SIGN}",
                style=discord.ButtonStyle.success,
                custom_id=f"{VOTE_GOOD}{plan_id}",
                disabled=not enabled,
                row=0,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="Change required",
                emoji="\N{PENCIL}",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{VOTE_CHANGE}{plan_id}",
                disabled=not enabled,
                row=0,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="Revise with AI",
                emoji="\N{ROBOT FACE}",
                style=discord.ButtonStyle.primary,
                custom_id=f"{REVISE}{plan_id}",
                disabled=not enabled or review != Verdict.CHANGES_REQUESTED,
                row=0,
            )
        )
    row = 1 if review is not None else None
    view.add_item(
        discord.ui.Button(
            label="Approve",
            style=discord.ButtonStyle.success,
            custom_id=f"{APPROVE}{plan_id}",
            disabled=not enabled or review not in (None, Verdict.LOOKS_GOOD),
            row=row,
        )
    )
    view.add_item(
        discord.ui.Button(
            label="Dry run",
            style=discord.ButtonStyle.secondary,
            custom_id=f"{PREVIEW}{plan_id}",
            disabled=not enabled,
            row=row,
        )
    )
    view.add_item(
        discord.ui.Button(
            label="Reject",
            style=discord.ButtonStyle.danger,
            custom_id=f"{REJECT}{plan_id}",
            disabled=not enabled,
            row=row,
        )
    )
    return view


class ChangeRequiredModal(discord.ui.Modal, title="What should change?"):
    """Opened by "Change required": the note is what the AI reads when revising."""

    note: discord.ui.TextInput = discord.ui.TextInput(
        label="Your suggestion",
        style=discord.TextStyle.paragraph,
        placeholder="e.g. Start with 10%, not 20%",
        required=False,
        max_length=300,
    )

    def __init__(self, bot: GuildgateBot, plan_id: str) -> None:
        super().__init__()
        self.bot = bot
        self.plan_id = plan_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.bot._record_vote(
            interaction, self.plan_id, Vote.CHANGE_REQUIRED, str(self.note.value or "")
        )


def rollback_button(plan_id: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="Roll back",
            emoji="↩️",
            style=discord.ButtonStyle.secondary,
            custom_id=f"{ROLLBACK}{plan_id}",
        )
    )
    return view


def receipt_buttons(plan_id: str, *, promotable: bool) -> discord.ui.View:
    """Roll back, plus Promote to production when the change is live in staging."""
    view = rollback_button(plan_id)
    if promotable:
        view.add_item(
            discord.ui.Button(
                label="Promote to production",
                emoji="🚀",
                style=discord.ButtonStyle.success,
                custom_id=f"{PROMOTE}{plan_id}",
            )
        )
    return view


def planning_error_message(exc: BaseException) -> str:
    """A short, member-safe reply for a failed planning call. Details stay in the logs."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if status == 429 or "RateLimit" in name:
        return (
            "The model is rate-limited right now, so I didn't plan anything. "
            "Nothing was changed. Try again in a minute."
        )
    if "Timeout" in name or "Connection" in name:
        return "I couldn't reach the model, so I didn't plan anything. Nothing was changed."
    return "I couldn't plan that, and nothing was changed. A Release Captain can check the logs."


class GuildgateBot(discord.Client):
    def __init__(
        self,
        steward: Steward,
        product_flags: ProductFlags | None = None,
        quest: QuestExperiment | None = None,
    ) -> None:
        intents = discord.Intents.default()
        # Needed for role sync (on_member_update). Messages that mention the bot include
        # their content without the privileged message-content intent.
        intents.members = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.steward = steward
        self.settings = steward.settings
        self.product_flags = product_flags
        self.quest = quest
        self.changelog: ChangeLog | None = None  # set by main.py
        self._refreshing: set[str] = set()
        self._stale: set[str] = set()
        self._refresh_tasks: set[asyncio.Task] = set()

    # --- live plan cards ------------------------------------------------------------

    def _remember(self, plan_id: str, sent) -> None:
        if sent is not None and getattr(sent, "channel", None) is not None:
            self.steward.store.remember_card(plan_id, sent.channel.id, sent.id)

    def schedule_card_refresh(self, plan_id: str, delay: float = 2.0) -> None:
        """Votes can arrive over HTTP (the web console, a simulation). Batch them into one
        card edit every `delay` seconds per plan, well inside Discord's rate limits."""
        if not self.is_ready():
            return
        if plan_id in self._refreshing:
            # A refresh is already waiting or in flight: make sure one more follows it,
            # so votes that land mid-edit still reach the card.
            self._stale.add(plan_id)
            return
        self._refreshing.add(plan_id)

        async def later() -> None:
            try:
                while True:
                    await asyncio.sleep(delay)
                    self._stale.discard(plan_id)
                    await self.refresh_card(plan_id)
                    if plan_id not in self._stale:
                        break
            finally:
                self._refreshing.discard(plan_id)

        self._spawn(later())

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._refresh_tasks.add(task)  # keep a reference until it finishes
        task.add_done_callback(self._refresh_tasks.discard)

    def schedule_new_card(self, plan_id: str) -> None:
        """A plan was created over HTTP (an MCP agent, the console): post its card to the
        audit channel so the people who must vote and approve can see it."""
        if self.is_ready():
            self._spawn(self.post_new_card(plan_id))

    async def post_new_card(self, plan_id: str) -> bool:
        stored = self.steward.store.get(plan_id)
        channel = self.get_channel(self.settings.discord_audit_channel_id)
        if stored is None or channel is None or self.steward.store.card(plan_id):
            return False
        embed, view = await self._plan_card(stored)
        if stored.request.startswith("revise "):
            author = "Revised plan: vote again"
        elif stored.requester_id == AGENT_REQUESTER_ID:
            author = "Proposed by an AI agent (MCP): needs a human"
        else:
            author = "Proposed from the Guildgate console"
        sent = await channel.send(embed=embed.set_author(name=author), view=view)
        self._remember(plan_id, sent)
        return True

    async def refresh_card(self, plan_id: str) -> bool:
        location = self.steward.store.card(plan_id)
        stored = self.steward.store.get(plan_id)
        if location is None or stored is None:
            return False
        channel = self.get_channel(location[0])
        if channel is None:
            return False
        embed, view = await self._plan_card(stored)
        try:
            await channel.get_partial_message(location[1]).edit(embed=embed, view=view)
        except discord.HTTPException as exc:
            log.warning("could not refresh the card for plan %s: %s", plan_id, exc)
            return False
        return True

    # --- helpers --------------------------------------------------------------------

    def _allowed_guild(self, guild: discord.abc.Snowflake | None) -> bool:
        """One deployment = one community: ignore every server except the configured one,
        so inviting this bot elsewhere never grants access to this Flagsmith project."""
        if guild is None:
            return False
        configured = self.settings.discord_guild_id
        return not configured or guild.id == configured

    def _is_approver(self, member: discord.abc.User) -> bool:
        if not isinstance(member, discord.Member):
            return False
        return any(role.name == self.settings.discord_approver_role for role in member.roles)

    async def audit(self, embed: discord.Embed, view: discord.ui.View | None = None) -> None:
        channel = self.get_channel(self.settings.discord_audit_channel_id)
        if isinstance(channel, discord.TextChannel):
            await channel.send(embed=embed, view=view or discord.utils.MISSING)

    async def _require_captain(self, message: discord.Message, what: str) -> bool:
        if self._is_approver(message.author):
            return True
        await message.reply(f"Only **{self.settings.discord_approver_role}** members can {what}.")
        return False

    async def _set_autonomy(self, message: discord.Message, level: str) -> None:
        """`@guildgate autonomy auto_staging` - a Flagsmith identity override for this server."""
        if not await self._require_captain(message, "change autonomy"):
            return
        autonomy = None if level in {"reset", "default"} else Autonomy(level)
        await self.steward.set_guild_autonomy(message.guild.id, autonomy)
        controls = await self.steward.controls.for_guild(message.guild.id)
        await message.reply(
            embed=controls_embed(controls, self.steward.store.recent(message.guild.id)).set_author(
                name=f"Autonomy for this server: {controls.autonomy.value} "
                "(stored as a Flagsmith identity override)"
            )
        )

    def _receipt(self, stored) -> tuple[discord.Embed, discord.ui.View]:
        """Receipt embed + buttons; staging changes say "ready to test" and offer Promote."""
        assert stored.receipt is not None
        source = self.settings.promote_from
        promotable = is_promotable(stored, source)
        embed = receipt_embed(
            stored, stored.receipt, ready_to_test_in=source if promotable else None
        )
        return embed, receipt_buttons(stored.id, promotable=promotable)

    async def _post_plan(self, message: discord.Message, proposal: Proposal) -> None:
        stored = proposal.stored
        if proposal.auto_applied and stored.receipt:
            embed, view = self._receipt(stored)
            await message.reply(embed=embed, view=view)
            await self.audit(*self._receipt(stored))
            return
        embed, view = await self._plan_card(stored, proposal.controls)
        self._remember(stored.id, await message.reply(embed=embed, view=view))

    async def _plan_card(self, stored, controls=None) -> tuple[discord.Embed, discord.ui.View]:
        """Plan embed + buttons, with the live vote count when community review is on."""
        controls = controls or await self.steward.controls.for_guild(stored.guild_id)
        review = None
        # A blocked plan can never be applied, so there's nothing to vote on.
        if (
            controls.review is not None
            and needs_review(stored)
            and stored.status != PlanStatus.BLOCKED
        ):
            review = await self.steward.review(stored.id)
        return (
            plan_embed(stored, controls, review),
            plan_buttons(
                stored.id,
                enabled=stored.status == PlanStatus.PENDING,
                review=review.verdict if review else None,
            ),
        )

    async def _record_vote(
        self, interaction: discord.Interaction, plan_id: str, vote: Vote, comment: str | None
    ) -> None:
        try:
            await self.steward.vote(
                plan_id, voter_id=interaction.user.id, vote=vote, comment=comment
            )
        except (KeyError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        stored = self.steward.store.get(plan_id)
        assert stored is not None
        embed, view = await self._plan_card(stored)
        await interaction.response.edit_message(embed=embed, view=view)
        await interaction.followup.send(
            "Thanks, your vote is counted. Vote again to change it.", ephemeral=True
        )

    async def _revise(self, interaction: discord.Interaction, plan_id: str) -> None:
        await interaction.response.defer()
        try:
            proposal = await self.steward.revise(
                plan_id, guild_id=interaction.guild.id, approver_id=interaction.user.id
            )
        except (PermissionError, ValueError) as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        old = self.steward.store.get(plan_id)
        if old is not None:
            embed, view = await self._plan_card(old)
            await interaction.edit_original_response(embed=embed, view=view)
        embed, view = await self._plan_card(proposal.stored, proposal.controls)
        sent = await interaction.followup.send(
            content=f"Revised from the community's feedback on plan {plan_id}. Vote again:",
            embed=embed.set_author(name="Revised plan"),
            view=view,
            wait=True,
        )
        self._remember(proposal.stored.id, sent)

    async def _doctor(self, message: discord.Message) -> None:
        from guildgate.doctor import render, run_checks

        if not await self._require_captain(message, "run the doctor"):
            return
        async with message.channel.typing():
            checks = await run_checks(self.settings)
        failures = sum(1 for c in checks if not c.ok and not c.warn)
        embed = discord.Embed(
            title="Guildgate doctor: " + ("all good" if not failures else f"{failures} to fix"),
            description=f"```\n{render(checks)[:3900]}\n```",
            colour=discord.Colour.green() if not failures else discord.Colour.red(),
        )
        await message.reply(embed=embed)

    async def _setup(self, message: discord.Message) -> None:
        """Create the roles and #audit channel Guildgate expects, if they're missing."""
        # Captains, or anyone who can manage the server (the first setup has no captains yet).
        perms = getattr(message.author, "guild_permissions", None)
        if not (self._is_approver(message.author) or (perms and perms.manage_guild)):
            await message.reply(
                f"Only **{self.settings.discord_approver_role}** members or server managers "
                "can run setup."
            )
            return
        guild = message.guild
        created: list[str] = []
        existing = {r.name for r in guild.roles}
        for name in [self.settings.discord_approver_role, *self.settings.discord_role_traits]:
            if name not in existing:
                try:
                    await guild.create_role(name=name, reason="Guildgate setup")
                    created.append(f"role **{name}**")
                except discord.Forbidden:
                    await message.reply("I need the **Manage Roles** permission to create roles.")
                    return
        audit = discord.utils.get(guild.text_channels, name="audit")
        if audit is None:
            try:
                audit = await guild.create_text_channel("audit", reason="Guildgate setup")
                created.append("channel **#audit**")
            except discord.Forbidden:
                await message.reply("I need the **Manage Channels** permission to create #audit.")
                return
        note = ""
        if audit.id != self.settings.discord_audit_channel_id:
            note = f"\nSet `GUILDGATE_DISCORD_AUDIT_CHANNEL_ID={audit.id}` in `.env` and restart."
        await message.reply(
            ("Created " + ", ".join(created) + "." if created else "Everything was already set up.")
            + note
            + "\nNext: give yourself **"
            + self.settings.discord_approver_role
            + "**, then run `@guildgate doctor`."
        )

    # --- events ---------------------------------------------------------------------

    async def on_ready(self) -> None:
        log.info("Logged in as %s", self.user)
        for guild in self.guilds:
            if not self._allowed_guild(guild):
                log.warning(
                    "Ignoring server %s (%s): not GUILDGATE_DISCORD_GUILD_ID", guild.name, guild.id
                )

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user not in message.mentions:
            return
        if not self._allowed_guild(message.guild):
            if message.guild is not None:
                await message.reply("This Guildgate is configured for a different server.")
            return
        text = re.sub(rf"<@!?{self.user.id}>", "", message.content).strip()
        lowered = text.lower()
        if not text or lowered == "help":
            await message.reply(HELP)
            return

        if lowered == "status":
            controls = await self.steward.controls.for_guild(message.guild.id)
            recent = self.steward.store.recent(message.guild.id)
            await message.reply(embed=controls_embed(controls, recent))
            return

        if lowered == "doctor":
            await self._doctor(message)
            return

        if lowered == "setup":
            await self._setup(message)
            return

        if lowered in {"post quest", "quest post", "post the quest"}:
            if not await self._require_captain(message, "post the quest"):
                return
            if self.quest is None:
                await message.reply(
                    "The member experiment isn't configured (GUILDGATE_PRODUCT_ENVIRONMENT_KEY)."
                )
                return
            embed, view = quest_ui.welcome_post()
            await message.channel.send(embed=embed, view=view)
            return

        if match := AUTONOMY_COMMAND.match(text):
            await self._set_autonomy(message, match["level"].lower())
            return

        if match := PROMOTE_COMMAND.match(text):
            await self._promote(
                message.guild.id, message.author.id, match["id"], reply=message.reply
            )
            return

        if match := ROLLBACK_COMMAND.match(text):
            await self._rollback(
                message.guild.id, message.author.id, match["id"], reply=message.reply
            )
            return

        if (window := parse_stale_query(text)) is not None:
            async with message.channel.typing():
                try:
                    proposal = await self.steward.stale_cleanup(
                        guild_id=message.guild.id, requester_id=message.author.id, window=window
                    )
                except Exception as exc:  # noqa: BLE001 - surface errors to the user
                    log.exception("stale-flag check failed")
                    await message.reply(planning_error_message(exc))
                    return
            await self._post_plan(message, proposal)
            return

        if query := parse_audit_query(text):
            found = self.changelog.since(query.since, query.environment) if self.changelog else []
            await message.reply(embed=changes_embed(summarise(found, query), len(found)))
            return

        async with message.channel.typing():
            try:
                proposal = await self.steward.propose(
                    guild_id=message.guild.id, requester_id=message.author.id, request=text
                )
            except Exception as exc:  # noqa: BLE001 - surface errors to the user
                log.exception("planning failed")
                await message.reply(planning_error_message(exc))
                return
        await self._post_plan(message, proposal)

    async def _rollback(self, guild_id: int, requester_id: int, plan_id: str, *, reply) -> None:
        try:
            proposal = await self.steward.rollback(
                plan_id, guild_id=guild_id, requester_id=requester_id
            )
        except KeyError:
            await reply(f"I don't know plan `{plan_id}`.")
            return
        except ValueError as exc:
            await reply(str(exc))
            return
        stored = proposal.stored
        await reply(
            embed=plan_embed(stored, proposal.controls).set_author(name="Rollback proposal"),
            view=plan_buttons(stored.id, enabled=stored.status == PlanStatus.PENDING),
        )

    async def _promote(self, guild_id: int, requester_id: int, plan_id: str, *, reply) -> None:
        try:
            proposal = await self.steward.promote(
                plan_id, guild_id=guild_id, requester_id=requester_id
            )
        except KeyError:
            await reply(f"I don't know plan `{plan_id}`.")
            return
        except ValueError as exc:
            await reply(str(exc))
            return
        embed, view = await self._plan_card(proposal.stored, proposal.controls)
        await reply(
            embed=embed.set_author(
                name=f"Tested in {self.settings.promote_from}? Approve to go live in "
                f"{self.settings.promote_to}."
            ),
            view=view,
        )

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        custom_id = (interaction.data or {}).get("custom_id", "")
        if not custom_id.startswith("gg:") or not self._allowed_guild(interaction.guild):
            return
        if custom_id.startswith("gg:quest:"):
            await self._quest_interaction(interaction, custom_id)
            return

        plan_id = custom_id.rsplit(":", 1)[-1]
        stored = self.steward.store.get(plan_id)
        if stored is None:
            await interaction.response.send_message("Unknown plan.", ephemeral=True)
            return

        if custom_id.startswith(PREVIEW):
            await interaction.response.defer(ephemeral=True, thinking=True)
            receipt = await self.steward.preview(plan_id)
            await interaction.followup.send(embed=receipt_embed(stored, receipt), ephemeral=True)
            return

        if custom_id.startswith(VOTE_GOOD):
            await self._record_vote(interaction, plan_id, Vote.LOOKS_GOOD, None)
            return
        if custom_id.startswith(VOTE_CHANGE):
            await interaction.response.send_modal(ChangeRequiredModal(self, plan_id))
            return

        if not self._is_approver(interaction.user):
            await interaction.response.send_message(
                f"Only members with the **{self.settings.discord_approver_role}** role can "
                "decide on plans.",
                ephemeral=True,
            )
            return

        if custom_id.startswith(PROMOTE):
            await interaction.response.defer()
            await self._promote(
                interaction.guild.id, interaction.user.id, plan_id, reply=interaction.followup.send
            )
            return

        if custom_id.startswith(REVISE):
            await self._revise(interaction, plan_id)
            return

        if custom_id.startswith(ROLLBACK):
            await interaction.response.defer()
            await self._rollback(
                interaction.guild.id, interaction.user.id, plan_id, reply=interaction.followup.send
            )
            return

        # Four-eyes rule: nobody approves their own high-risk change.
        if (
            custom_id.startswith(APPROVE)
            and stored.decision.risk == RiskLevel.HIGH
            and interaction.user.id == stored.requester_id
        ):
            await interaction.response.send_message(
                "High-risk plans need a second person to approve them.", ephemeral=True
            )
            return

        if custom_id.startswith(REJECT):
            self.steward.reject(plan_id, interaction.user.id)
            updated = self.steward.store.get(plan_id) or stored
            embed, view = await self._plan_card(updated)
            await interaction.response.edit_message(embed=embed, view=view)
            return

        await interaction.response.defer()
        try:
            applied = await self.steward.approve(plan_id, interaction.user.id, interaction.guild.id)
        except (PermissionError, ValueError) as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        embed, view = await self._plan_card(applied)
        await interaction.edit_original_response(embed=embed, view=view)
        if applied.receipt:
            if applied.status == PlanStatus.APPLIED:
                embed, view = self._receipt(applied)
                await interaction.followup.send(embed=embed, view=view)
                await self.audit(*self._receipt(applied))
            else:
                embed = receipt_embed(applied, applied.receipt)
                await interaction.followup.send(embed=embed)
                await self.audit(embed)

    async def _quest_interaction(self, interaction: discord.Interaction, custom_id: str) -> None:
        if self.quest is None:
            await interaction.response.send_message("The quest isn't configured.", ephemeral=True)
            return
        member = interaction.user
        roles = {r.name for r in getattr(member, "roles", [])}
        reason = is_excluded(roles, member.bot, self.settings.experiment_excluded_roles)

        if custom_id == quest_ui.START:
            await interaction.response.defer(ephemeral=True, thinking=True)
            assignment = await self.quest.start(member.id, reason)
            embed, view = quest_ui.first_card(assignment)
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
            return

        if custom_id.startswith(quest_ui.NEXT):
            step = int(custom_id.removeprefix(quest_ui.NEXT))
            from guildgate.quest import Assignment

            assignment = Assignment(QuestVariant.GUIDED, bool(reason), reason)
            embed, view = quest_ui.guided_card(assignment, step)
            await interaction.response.edit_message(embed=embed, view=view)
            return

        if custom_id == quest_ui.DONE:
            first = await self.quest.complete(member.id, excluded=bool(reason))
            await interaction.response.edit_message(embed=quest_ui.completed_card(first), view=None)

    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if not self._allowed_guild(after.guild):
            return
        if self.product_flags is None or {r.id for r in before.roles} == {
            r.id for r in after.roles
        }:
            return
        traits = traits_for({r.name for r in after.roles}, self.settings.discord_role_traits)
        await self.product_flags.sync_member(after.id, traits)
        log.info("Synced roles for %s: %s", after.id, traits)
