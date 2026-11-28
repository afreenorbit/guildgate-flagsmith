"""The Steward: one place that turns a request into a governed, auditable change.

    request -> controls (Flagsmith) -> snapshot (Flagsmith) -> plan (Claude)
            -> policy (deterministic) -> store -> [community vote, if on]
            -> [human approval] -> execute -> receipt

The Discord bot and the HTTP API are both thin shells around this class.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from guildgate.agent_controls import (
    AUTONOMY,
    KILL_SWITCH,
    AgentControlClient,
    AgentControls,
    Autonomy,
)
from guildgate.approvals import ApprovalStore, PlanStatus, StoredPlan
from guildgate.config import Settings
from guildgate.executor import Executor, promotion_actions, rollback_actions, same_flag
from guildgate.flagsmith_admin import FlagsmithAdmin
from guildgate.models import ActionType, ChangePlan
from guildgate.planner import Planner, PlanResult
from guildgate.policy import evaluate
from guildgate.review import ReviewPolicy, Tally, Verdict, Vote, revision_request, tally
from guildgate.stale import DEFAULT_WINDOW, cleanup_plan, find_stale, humanise

REVISE_PREFIX = "revise "


def root_request(request: str) -> str:
    """The member's original words, without the `revise <id>:` prefixes of revisions."""
    while request.startswith(REVISE_PREFIX) and ": " in request:
        request = request.split(": ", 1)[1]
    return request


def needs_review(stored: StoredPlan) -> bool:
    """Rollbacks skip the vote: they restore a state that was already live."""
    return not stored.request.startswith("rollback ")


def is_promotable(stored: StoredPlan, source: str) -> bool:
    """An applied plan whose receipt changed flags in `source` (staging) can be promoted."""
    if stored.status != PlanStatus.APPLIED or stored.receipt is None:
        return False
    if stored.request.startswith(("rollback ", "promote ")):
        return False
    return bool(promotion_actions(stored.receipt, source, source))


@dataclass
class Proposal:
    stored: StoredPlan
    result: PlanResult
    controls: AgentControls
    auto_applied: bool = False


class Steward:
    def __init__(
        self,
        settings: Settings,
        *,
        admin: FlagsmithAdmin,
        planner: Planner,
        controls: AgentControlClient,
        store: ApprovalStore,
    ) -> None:
        self.settings = settings
        self.admin = admin
        self.planner = planner
        self.controls = controls
        self.store = store
        self.executor = Executor(admin)

    @classmethod
    def from_settings(cls, settings: Settings) -> Steward:
        return cls(
            settings,
            admin=FlagsmithAdmin(
                settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
            ),
            planner=Planner.from_settings(settings),
            controls=AgentControlClient(settings.control_environment_key, settings.flagsmith_url),
            store=ApprovalStore(settings.database_path),
        )

    async def propose(self, *, guild_id: int, requester_id: int, request: str) -> Proposal:
        controls = await self.controls.for_guild(guild_id)
        if controls.halted:
            # Kill switch on: refuse straight away, without spending a model call.
            result = PlanResult(
                plan=ChangePlan(
                    summary="Guildgate is halted by its kill switch.",
                    rationale="guildgate_kill_switch is ON in Flagsmith; nothing was planned.",
                ),
                strategy=controls.planner_strategy,
                input_tokens=0,
                output_tokens=0,
                latency_ms=0,
            )
        else:
            snapshot = await self.admin.snapshot(self.settings.managed_environments)
            result = await self.planner.plan(request, snapshot, controls.planner_strategy)
        decision = evaluate(
            result.plan,
            controls,
            managed_environments=self.settings.managed_environments,
            protected_environments=self.settings.protected_environments,
        )
        stored = self.store.create(
            guild_id=guild_id,
            requester_id=requester_id,
            request=request,
            plan=result.plan,
            decision=decision,
        )
        proposal = Proposal(stored=stored, result=result, controls=controls)

        if decision.allowed and not decision.requires_approval and controls.review is None:
            # auto_staging + low risk: the policy, not a human, approved it.
            self.store.decide(stored.id, PlanStatus.APPROVED, decided_by=0)
            await self.apply(stored.id)
            proposal.auto_applied = True
            proposal.stored = self.store.get(stored.id) or stored
        return proposal

    async def preview(self, plan_id: str):
        stored = self.store.get(plan_id)
        if stored is None:
            raise KeyError(plan_id)
        return await self.executor.run(plan_id, stored.plan, dry_run=True)

    async def approve(self, plan_id: str, approver_id: int, guild_id: int) -> StoredPlan:
        # Re-check the kill switch at approval time: it may have been flipped since.
        controls = await self.controls.for_guild(guild_id, fresh=True)
        if controls.halted:
            raise PermissionError("The Guildgate kill switch is on; nothing can be applied.")
        stored = self.store.get(plan_id)
        if stored is not None and controls.review is not None and needs_review(stored):
            review = self._tally(plan_id, controls.review)
            if review.verdict != Verdict.LOOKS_GOOD:
                raise PermissionError(
                    "Community review hasn't approved this plan yet: " + review.line()
                )
        if not self.store.decide(plan_id, PlanStatus.APPROVED, approver_id):
            raise ValueError("This plan is no longer pending.")
        return await self.apply(plan_id)

    def reject(self, plan_id: str, approver_id: int) -> bool:
        return self.store.decide(plan_id, PlanStatus.REJECTED, approver_id)

    # --- community review ---------------------------------------------------------------

    def _tally(self, plan_id: str, policy: ReviewPolicy) -> Tally:
        return tally(self.store.votes(plan_id), policy)

    async def review(self, plan_id: str) -> Tally:
        stored = self.store.get(plan_id)
        if stored is None:
            raise KeyError(plan_id)
        controls = await self.controls.for_guild(stored.guild_id)
        return self._tally(plan_id, controls.review or ReviewPolicy())

    async def vote(
        self, plan_id: str, *, voter_id: int, vote: Vote, comment: str | None = None
    ) -> Tally:
        """Record one member's vote (a second vote replaces the first). Pending plans only."""
        stored = self.store.get(plan_id)
        if stored is None:
            raise KeyError(plan_id)
        if stored.status != PlanStatus.PENDING:
            raise ValueError(f"Plan {plan_id} is {stored.status.value}; voting has closed.")
        self.store.cast_vote(plan_id, voter_id, vote, comment)
        return await self.review(plan_id)

    async def revise(self, plan_id: str, *, guild_id: int, approver_id: int) -> Proposal:
        """The community asked for changes: plan again from the request and their feedback.

        The old plan is marked superseded; the new one is policy-checked and goes back to
        the vote. Nothing is applied here.
        """
        original = self.store.get(plan_id)
        if original is None:
            raise KeyError(plan_id)
        if original.status != PlanStatus.PENDING:
            raise ValueError(f"Plan {plan_id} is {original.status.value}, not pending.")
        controls = await self.controls.for_guild(guild_id, fresh=True)
        if controls.halted:
            raise PermissionError("The Guildgate kill switch is on; nothing can be planned.")
        review = self._tally(plan_id, controls.review or ReviewPolicy())
        if review.verdict != Verdict.CHANGES_REQUESTED:
            raise ValueError(
                "Only a plan the community asked to change can be revised: " + review.line()
            )

        request = root_request(original.request)
        actions = "; ".join(a.model_dump_json(exclude_none=True) for a in original.plan.actions)
        snapshot = await self.admin.snapshot(self.settings.managed_environments)
        result = await self.planner.plan(
            revision_request(request, original.plan.summary, actions or "(none)", review),
            snapshot,
            controls.planner_strategy,
        )
        decision = evaluate(
            result.plan,
            controls,
            managed_environments=self.settings.managed_environments,
            protected_environments=self.settings.protected_environments,
        )
        if not self.store.supersede(plan_id, approver_id):
            raise ValueError(f"Plan {plan_id} is no longer pending.")
        stored = self.store.create(
            guild_id=guild_id,
            requester_id=original.requester_id,
            request=f"{REVISE_PREFIX}{plan_id}: {request}",
            plan=result.plan,
            decision=decision,
        )
        return Proposal(stored=stored, result=result, controls=controls)

    async def rollback(self, plan_id: str, *, guild_id: int, requester_id: int) -> Proposal:
        """Propose undoing an applied plan, from the before-states in its receipt.

        The rollback is an ordinary plan: policy-checked, shown with a dry run and applied
        only after a Release Captain approves it (rollbacks are at least medium risk).
        No model is involved, so it works even when the model provider is down.
        """
        original = self.store.get(plan_id)
        if original is None:
            raise KeyError(plan_id)
        if original.status != PlanStatus.APPLIED or original.receipt is None:
            raise ValueError(
                f"Plan {plan_id} hasn't been applied, so there is nothing to roll back."
            )
        actions = rollback_actions(original.receipt)
        if not actions:
            raise ValueError(f"Plan {plan_id} changed no flags that can be restored.")
        controls = await self.controls.for_guild(guild_id, fresh=True)
        plan = ChangePlan(
            summary=f"Roll back plan {plan_id}: {original.plan.summary}"[:240],
            rationale=(
                f"Restores {len(actions)} flag(s) exactly as plan {plan_id}'s receipt recorded "
                "them before it was applied."
            ),
            actions=actions,
        )
        decision = evaluate(
            plan,
            controls,
            managed_environments=self.settings.managed_environments,
            protected_environments=self.settings.protected_environments,
            rollback=True,
        )
        if controls.halted:
            decision.allowed = False
        stored = self.store.create(
            guild_id=guild_id,
            requester_id=requester_id,
            request=f"rollback {plan_id}",
            plan=plan,
            decision=decision,
        )
        result = PlanResult(
            plan=plan,
            strategy=controls.planner_strategy,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
        )
        return Proposal(stored=stored, result=result, controls=controls)

    async def stale_cleanup(
        self, *, guild_id: int, requester_id: int, window: timedelta = DEFAULT_WINDOW
    ) -> Proposal:
        """Propose archiving flags nobody has touched for `window` (no model involved).

        The plan is built by the deterministic finder in `guildgate.stale`, policy-checked
        with `cleanup=True` (archive is at least medium risk, so it always needs a human)
        and stored like any other plan: dry run, Approve, receipt and Roll back all apply.
        """
        controls = await self.controls.for_guild(guild_id, fresh=True)
        report = await find_stale(self.admin, self.settings.managed_environments, window)
        plan = cleanup_plan(report)
        decision = evaluate(
            plan,
            controls,
            managed_environments=self.settings.managed_environments,
            protected_environments=self.settings.protected_environments,
            cleanup=True,
        )
        stored = self.store.create(
            guild_id=guild_id,
            requester_id=requester_id,
            request=f"stale flags older than {humanise(window)}",
            plan=plan,
            decision=decision,
        )
        result = PlanResult(
            plan=plan,
            strategy=controls.planner_strategy,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
        )
        return Proposal(stored=stored, result=result, controls=controls)

    async def promote(self, plan_id: str, *, guild_id: int, requester_id: int) -> Proposal:
        """Propose copying an applied, tested staging change to production.

        Like rollback, no model is involved: the production plan is built from the
        receipt, so production gets exactly what was tested. It always needs a human
        approval, and it is refused if staging changed after the plan was applied.
        """
        source, target = self.settings.promote_from, self.settings.promote_to
        original = self.store.get(plan_id)
        if original is None:
            raise KeyError(plan_id)
        if original.request.startswith(("rollback ", "promote ")):
            raise ValueError("Only changes someone asked for can be promoted.")
        if original.status != PlanStatus.APPLIED or original.receipt is None:
            raise ValueError(f"Plan {plan_id} hasn't been applied in {source} yet.")
        waiting = next(
            (
                p
                for p in self.store.list(200)
                if p.request == f"promote {plan_id}" and p.status == PlanStatus.PENDING
            ),
            None,
        )
        if waiting is not None:
            raise ValueError(
                f"Plan {waiting.id} is already waiting to promote this change: approve or reject it."
            )
        actions = promotion_actions(original.receipt, source, target)
        if not actions:
            raise ValueError(
                f"Plan {plan_id} changed nothing in {source}, so there's nothing to promote."
            )

        # Promote what was tested, not whatever staging looks like now.
        tested: dict[str, dict] = {}
        for result in original.receipt.results:
            action = result.action
            if (
                result.ok
                and result.after is not None
                and action.feature
                and action.type not in (ActionType.CREATE_SEGMENT, ActionType.RESTORE_FLAG)
                and (action.environment or "").lower() == source.lower()
            ):
                tested[action.feature] = result.after
        for feature, after in tested.items():
            if not same_flag(await self.executor.current_flag(source, feature), after):
                raise ValueError(
                    f"`{feature}` in {source} has changed since plan {plan_id} was applied "
                    "(maybe it was rolled back). Test the current state, then ask again."
                )

        controls = await self.controls.for_guild(guild_id, fresh=True)
        plan = ChangePlan(
            summary=f"Promote plan {plan_id} to {target}",
            rationale=(
                f"Copies exactly the change that was applied and tested in {source} to "
                f"{target}. Nothing else changes.\n> {original.plan.summary}"
            )[:1000],
            actions=actions,
        )
        decision = evaluate(
            plan,
            controls,
            managed_environments=self.settings.managed_environments,
            protected_environments=self.settings.protected_environments,
            promotion=True,
        )
        stored = self.store.create(
            guild_id=guild_id,
            requester_id=requester_id,
            request=f"promote {plan_id}",
            plan=plan,
            decision=decision,
        )
        result = PlanResult(
            plan=plan,
            strategy=controls.planner_strategy,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
        )
        return Proposal(stored=stored, result=result, controls=controls)

    async def apply(self, plan_id: str) -> StoredPlan:
        stored = self.store.get(plan_id)
        if stored is None or stored.status != PlanStatus.APPROVED:
            raise ValueError("Only approved plans can be applied.")
        receipt = await self.executor.run(plan_id, stored.plan, dry_run=False)
        self.store.record_receipt(plan_id, receipt)
        updated = self.store.get(plan_id)
        assert updated is not None
        return updated

    def _invalidate_controls(self) -> None:
        invalidate = getattr(self.controls, "invalidate", None)
        if invalidate:
            invalidate()

    # --- operator controls (all stored in Flagsmith, so Flagsmith stays the source of truth)

    async def _control_env_key(self) -> str:
        return (await self.admin.environment("guildgate-control")).api_key

    async def set_kill_switch(self, enabled: bool) -> None:
        """Flip the agent's kill switch for every server (control environment default)."""
        feature = await self.admin.feature(KILL_SWITCH)
        await self.admin.patch_flag(
            await self._control_env_key(), feature.id, {"environment_default": {"enabled": enabled}}
        )
        self._invalidate_controls()

    async def set_guild_autonomy(self, guild_id: int, autonomy: Autonomy | None) -> None:
        """Per-server autonomy as a Flagsmith identity override on `guild:<id>`.

        ``None`` removes the override, so the server falls back to the default.
        """
        feature = await self.admin.feature(AUTONOMY)
        key = await self._control_env_key()
        identifier = f"guild:{guild_id}"
        if autonomy is None:
            await self.admin.clear_identity_override(key, identifier, feature.id)
        else:
            await self.admin.set_identity_override(
                key, identifier, feature.id, enabled=True, value=autonomy.value
            )
        self._invalidate_controls()

    async def guild_overrides(self) -> list[dict]:
        """Every server with an identity override in the control environment."""
        key = await self._control_env_key()
        features = {f.id: f.name for f in await self.admin.features()}
        found = await self.admin._request(
            "GET",
            f"/api/v1/environments/{key}/identities/",
            params={"q": "guild:", "page_size": 100},
        )
        servers = []
        for identity in found.get("results", []) if isinstance(found, dict) else found:
            if not identity["identifier"].startswith("guild:"):
                continue
            overrides = await self.admin.identity_overrides(key, identity["id"])
            if overrides:
                servers.append(
                    {
                        "guild_id": identity["identifier"].split(":", 1)[1],
                        "overrides": {
                            features.get(o["feature"], str(o["feature"])): {
                                "enabled": o["enabled"],
                                "value": o.get("feature_state_value"),
                            }
                            for o in overrides
                        },
                    }
                )
        return servers
