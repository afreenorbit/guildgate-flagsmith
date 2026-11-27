"""Turns a natural-language release request into a structured ChangePlan (Claude or Groq).

Three strategies exist, and they are what the Track 01 experiments compare:

* ``stale_catalogue`` (control) - the model sees only the *names* of environments, flags
  and segments, the way most chat-ops bots and copy-pasted docs give agents context.
* ``live_state`` (treatment) - the model also sees the live state of every flag: whether
  it is on, its value, and its segment overrides.
* ``hybrid`` (follow-up treatment) - names of everything, plus live state only for the
  flags the request is about, chosen deterministically by ``relevant_flags``.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

import anthropic

from guildgate.agent_controls import PlannerStrategy
from guildgate.models import ChangePlan, ProjectSnapshot

SYSTEM_PROMPT = """\
You are Guildgate, a release assistant for a product team. Team members ask you, in
plain English, to change feature flags in Flagsmith. You turn each request into a
ChangePlan. You never execute anything yourself: a deterministic policy engine and a
human release captain review every plan before it runs.

How to plan:
- Use only the environment, feature and segment names you are given. Never invent one.
  If the request needs a segment that does not exist, add a create_segment action first.
- Prefer the smallest change that satisfies the request. Do not touch flags or
  environments the request does not mention.
- If no environment is named, assume "staging". Only touch "production" when the request
  names it explicitly.
- Percentage rollouts to part of a segment use set_segment_override with `percentage`.
  For a percentage of everyone, use the segment "everyone" if it exists.
- "Kill", "turn off now", "emergency" and similar mean the kill_switch action.
- Requests that depend on the current state ("bump it by 10%", "turn off whatever is on
  for beta testers") must be resolved against the state you are shown. If you are not
  shown enough state to resolve them safely, set clarification_needed instead of guessing.
- If the request is ambiguous or unsafe, return no actions and set clarification_needed.
- Write the summary as one sentence a release captain can approve at a glance.
- Never use the restore_flag, archive_feature or unarchive_feature actions: they are
  reserved for Guildgate's own rollbacks and stale-flag cleanup ("@guildgate stale flags"). To
  undo something, ask the release captain to use the Roll back button on its receipt.
"""


@dataclass(frozen=True)
class PlanResult:
    plan: ChangePlan
    strategy: PlannerStrategy
    input_tokens: int
    output_tokens: int
    latency_ms: int
    refused: bool = False


# "every flag", "everything that is on", "which flags": the request is about all flags.
_ALL_FLAGS = re.compile(r"\b(every|everything|all|which flags|any flags?)\b", re.IGNORECASE)


def _mentions(text: str, name: str) -> bool:
    """`pricing_banner` matches "pricing_banner" and "pricing banner"; a segment matches
    its name with or without a trailing "s" ("Supporter" / "Supporters")."""
    variants = {name.lower(), name.lower().replace("_", " ")}
    variants |= {v.rstrip("s") for v in variants if len(v) > 3}
    return any(re.search(rf"\b{re.escape(v)}s?\b", text) for v in variants)


def relevant_flags(request: str, snapshot: ProjectSnapshot) -> set[str]:
    """The flags the hybrid planner gets live state for. Deterministic, no model.

    1. flags named in the request;
    2. flags with an override on a segment named in the request;
    3. if the request quantifies over flags ("every", "all", "which flags"), every
       flag: the same context as live_state.
    """
    text = request.lower()
    named = {f for f in snapshot.features if _mentions(text, f)}
    # "Beta testers (20%)" is named by "beta testers".
    segments = {s["name"] for s in snapshot.segments if _mentions(text, s["name"].split(" (")[0])}
    by_segment = {
        flag.feature
        for flag in snapshot.flags
        for override in flag.segment_overrides
        if override.get("segment") in segments
    }
    found = named | by_segment
    if _ALL_FLAGS.search(text):
        return set(snapshot.features)
    return found


def render_context(snapshot: ProjectSnapshot, strategy: PlannerStrategy, request: str = "") -> str:
    catalogue = {
        "environments": snapshot.environments,
        "features": snapshot.features,
        "segments": [s["name"] for s in snapshot.segments],
    }
    if strategy == PlannerStrategy.STALE_CATALOGUE:
        return "Project catalogue (names only):\n" + json.dumps(catalogue, indent=2)

    if strategy == PlannerStrategy.HYBRID:
        wanted = relevant_flags(request, snapshot)
        focused = {
            **catalogue,
            "flags": [flag.model_dump() for flag in snapshot.flags if flag.feature in wanted],
        }
        return (
            "Project catalogue, plus the live state (read from Flagsmith just now) of only "
            "the flags this request is about. Flags not listed under `flags` exist, but "
            "their state was not loaded:\n" + json.dumps(focused, indent=2)
        )

    live = {
        **catalogue,
        "segments": snapshot.segments,
        "flags": [flag.model_dump() for flag in snapshot.flags],
    }
    return "Live project state, read from Flagsmith just now:\n" + json.dumps(live, indent=2)


class Planner:
    def __init__(
        self,
        client: anthropic.AsyncAnthropic | None = None,
        *,
        model: str = "claude-opus-5-5",
        effort: str = "medium",
    ) -> None:
        self._client = client or anthropic.AsyncAnthropic()
        self._model = model
        self._effort = effort

    @classmethod
    def from_settings(cls, settings) -> Planner | GroqPlanner:
        """Pick the provider: GUILDGATE_LLM_PROVIDER, or whichever key is set."""
        provider = settings.llm_provider
        if provider == "auto":
            provider = (
                "groq"
                if settings.groq_api_key and not settings.anthropic_api_key
                else ("anthropic")
            )
        if provider == "groq":
            return GroqPlanner.from_settings(settings)
        client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key or None)
        return cls(client, model=settings.anthropic_model, effort=settings.anthropic_effort)

    @property
    def label(self) -> str:
        return f"anthropic/{self._model}"

    async def plan(
        self, request: str, snapshot: ProjectSnapshot, strategy: PlannerStrategy
    ) -> PlanResult:
        started = time.perf_counter()
        response = await self._client.beta.messages.parse(
            model=self._model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": f"{render_context(snapshot, strategy, request)}\n\nRequest:\n{request}",
                }
            ],
            output_format=ChangePlan,
            output_config={"effort": self._effort},
            # If the primary model declines, the API retries on a fallback model in-call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        refused = response.stop_reason == "refusal"
        plan = response.parsed_output if not refused else None
        if plan is None:
            plan = ChangePlan(
                summary="No plan produced.",
                rationale="The model declined or returned no structured output.",
                clarification_needed="Please rephrase the request.",
            )

        return PlanResult(
            plan=plan,
            strategy=strategy,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=latency_ms,
            refused=refused,
        )


class GroqPlanner:
    """The same planner on Groq (OpenAI-compatible chat completions, free tier available).

    Uses best-effort JSON-schema structured output (supported by ``openai/gpt-oss-*``),
    validates the reply with pydantic, and asks once more with the validation error if
    the reply doesn't fit. Free-tier limits are low (about 30 requests and 8K tokens a
    minute), so the SDK retries 429s with backoff.
    """

    def __init__(self, client, *, model: str = "openai/gpt-oss-120b", effort: str = "medium"):
        self._client = client
        self._model = model
        self._effort = effort

    @classmethod
    def from_settings(cls, settings) -> GroqPlanner:
        import groq

        client = groq.AsyncGroq(api_key=settings.groq_api_key or None, max_retries=8)
        return cls(client, model=settings.groq_model, effort=settings.anthropic_effort)

    @property
    def label(self) -> str:
        return f"groq/{self._model}"

    async def plan(
        self, request: str, snapshot: ProjectSnapshot, strategy: PlannerStrategy
    ) -> PlanResult:
        started = time.perf_counter()
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"{render_context(snapshot, strategy, request)}\n\nRequest:\n{request}",
            },
        ]
        input_tokens = output_tokens = 0
        plan: ChangePlan | None = None
        for _attempt in range(2):
            extra = (
                {"reasoning_effort": self._effort}
                if self._model.startswith("openai/gpt-oss")
                else {}
            )
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "change_plan",
                        "schema": ChangePlan.model_json_schema(),
                    },
                },
                max_completion_tokens=8000,
                **extra,
            )
            if response.usage:
                input_tokens += response.usage.prompt_tokens
                output_tokens += response.usage.completion_tokens
            content = response.choices[0].message.content or ""
            try:
                plan = ChangePlan.model_validate_json(content)
                break
            except ValueError as exc:
                messages += [
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": f"That JSON doesn't match the schema: {exc}. Reply with corrected JSON only.",
                    },
                ]
        if plan is None:
            plan = ChangePlan(
                summary="No plan produced.",
                rationale="The model returned JSON that didn't match the plan schema.",
                clarification_needed="Please rephrase the request.",
            )
        return PlanResult(
            plan=plan,
            strategy=strategy,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
