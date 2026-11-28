"""One-off setup of a fresh self-hosted Flagsmith project for Guildgate.

Creates (idempotently) the environments, the agent's control flags, demo product flags
and segments. The experiment itself is created in the Flagsmith dashboard on the
``evals`` environment - see docs/EXPERIMENT.md.

    GUILDGATE_FLAGSMITH_ADMIN_KEY=... GUILDGATE_FLAGSMITH_PROJECT_ID=1 guildgate-bootstrap
"""

from __future__ import annotations

import argparse
import asyncio
import re
from pathlib import Path

from guildgate.agent_controls import (
    ALLOWED_ACTIONS,
    AUTONOMY,
    KILL_SWITCH,
    PLANNER_STRATEGY,
    Autonomy,
    PlannerStrategy,
)
from guildgate.config import get_settings
from guildgate.executor import to_request_body
from guildgate.flagsmith_admin import FlagsmithAdmin, FlagsmithError
from guildgate.models import ActionType
from guildgate.quest import QUEST_FLAG, QuestVariant
from guildgate.review import REVIEW_FLAG

ENVIRONMENTS = ["staging", "production", "guildgate-control", "evals"]

CONTROL_FLAGS = {
    KILL_SWITCH: "When ON, Guildgate refuses to plan or apply anything.",
    AUTONOMY: "suggest | approve | auto_staging",
    ALLOWED_ACTIONS: "Comma-separated action types the agent may propose.",
    REVIEW_FLAG: 'When ON, members vote on every plan first. Value: {"quorum": 25, "approve_share": 0.6}',
}

PRODUCT_FLAGS = {
    "new_onboarding": "Redesigned first-run onboarding.",
    "dark_mode": "Dark theme.",
    "checkout_v2": "New checkout flow.",
    "ai_search": "AI-powered search.",
    "pricing_banner": "Banner text on the pricing page.",
}

SEGMENTS = {
    "Beta testers": [{"operator": "EQUAL", "property": "beta_tester", "value": "true"}],
    "Supporters": [{"operator": "EQUAL", "property": "supporter", "value": "true"}],
    "Staff": [{"operator": "EQUAL", "property": "staff", "value": "true"}],
}


async def ensure_environments(admin: FlagsmithAdmin) -> dict[str, str]:
    existing = {e.name: e.api_key for e in await admin.environments()}
    for name in ENVIRONMENTS:
        if name not in existing:
            row = await admin._request(
                "POST", "/api/v1/environments/", json={"name": name, "project": admin.project_id}
            )
            existing[name] = row["api_key"]
            print(f"created environment {name}")
    return existing


async def ensure_features(admin: FlagsmithAdmin) -> None:
    existing = {f.name for f in await admin.features()}
    for name, description in {**CONTROL_FLAGS, **PRODUCT_FLAGS}.items():
        if name not in existing:
            await admin.create_feature(name, description)
            print(f"created feature {name}")
    if PLANNER_STRATEGY not in existing:
        # Control is the environment default; the treatment is a 50% variant.
        await admin.create_feature(
            PLANNER_STRATEGY,
            "Which planner strategy the agent uses. Compared in the Track 01 experiment.",
            type="MULTIVARIATE",
            initial_value=PlannerStrategy.STALE_CATALOGUE.value,
            multivariate_options=[
                {
                    "type": "unicode",
                    "string_value": PlannerStrategy.LIVE_STATE.value,
                    "key": PlannerStrategy.LIVE_STATE.value,  # no key = no exposures
                    "default_percentage_allocation": 50,
                },
                {
                    "type": "unicode",
                    "string_value": PlannerStrategy.HYBRID.value,
                    "key": PlannerStrategy.HYBRID.value,
                    "default_percentage_allocation": 0,
                },
            ],
        )
        print(f"created multivariate feature {PLANNER_STRATEGY}")
    if QUEST_FLAG not in existing:
        # The member experiment: control = checklist, treatment = guided (50/50).
        await admin.create_feature(
            QUEST_FLAG,
            "First-quest card members see in Discord. Compared in the member experiment.",
            type="MULTIVARIATE",
            initial_value=QuestVariant.CHECKLIST.value,
            multivariate_options=[
                {
                    "type": "unicode",
                    "string_value": QuestVariant.GUIDED.value,
                    "key": QuestVariant.GUIDED.value,
                    "default_percentage_allocation": 50,
                }
            ],
        )
        print(f"created multivariate feature {QUEST_FLAG}")


async def ensure_segments(admin: FlagsmithAdmin) -> None:
    existing = {s.name for s in await admin.segments()}
    for name, conditions in SEGMENTS.items():
        if name not in existing:
            await admin.create_segment(name, conditions, description="Synced from Discord roles")
            print(f"created segment {name}")


async def configure_control_environment(admin: FlagsmithAdmin, api_key: str) -> None:
    values = {
        AUTONOMY: (True, Autonomy.APPROVE.value),
        ALLOWED_ACTIONS: (True, ",".join(a.value for a in ActionType)),
        KILL_SWITCH: (False, None),
    }
    for name, (enabled, value) in values.items():
        feature = await admin.feature(name)
        body = {
            "environment_default": {
                "enabled": enabled,
                "value": {"type": "string", "value": value} if value else None,
            }
        }
        await admin.patch_flag(api_key, feature.id, body)
        print(f"set {name} in guildgate-control")


async def enable_planner_strategy(
    admin: FlagsmithAdmin, api_keys: list[str], feature_name: str = PLANNER_STRATEGY
) -> None:
    """Experiments only record exposures for *enabled* flags, so switch the MV flag on,
    keeping its control value and variant weights."""
    feature = await admin.feature(feature_name)
    for api_key in api_keys:
        flag = await admin.get_flag(api_key, feature.id)
        if flag["environment_default"]["enabled"]:
            continue  # already on; and once an experiment exists Flagsmith locks the flag
        body = to_request_body(flag)
        body["environment_default"]["enabled"] = True
        try:
            await admin.put_flag(api_key, feature.id, body)
        except FlagsmithError as exc:
            if "system_segment_modification" not in str(exc):
                raise
            print(f"{feature_name} is managed by an experiment there; left as is")
    print(f"{feature_name} is enabled where needed")


def write_env(values: dict[str, str]) -> Path:
    path = Path.cwd() / ".env"
    if not path.exists() and (Path.cwd().parent / ".env").exists():
        path = Path.cwd().parent / ".env"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    for key, value in values.items():
        if re.search(rf"^{key}=.*$", text, flags=re.M):
            text = re.sub(rf"^{key}=.*$", f"{key}={value}", text, flags=re.M)
        else:
            text = text.rstrip("\n") + f"\n{key}={value}\n"
    path.write_text(text, encoding="utf-8")
    return path


async def run(write: bool, webhook_url: str | None = None) -> dict[str, str]:
    settings = get_settings()
    admin = FlagsmithAdmin(
        settings.flagsmith_url, settings.flagsmith_admin_key, settings.flagsmith_project_id
    )
    try:
        keys = await ensure_environments(admin)
        await ensure_features(admin)
        await ensure_segments(admin)
        await configure_control_environment(admin, keys["guildgate-control"])
        await enable_planner_strategy(admin, [keys["guildgate-control"], keys["evals"]])
        await enable_planner_strategy(admin, [keys["staging"]], feature_name=QUEST_FLAG)
        if webhook_url:
            # Every flag change in staging/production reaches Guildgate's change log + #audit.
            for name in ("staging", "production"):
                created = await admin.ensure_webhook(
                    keys[name], webhook_url, settings.flagsmith_webhook_secret
                )
                print(f"webhook for {name}: {'created' if created else 'already there'}")
    except FlagsmithError as exc:
        raise SystemExit(f"Bootstrap failed: {exc}") from exc
    finally:
        await admin.aclose()

    env_vars = {
        "guildgate-control": "GUILDGATE_CONTROL_ENVIRONMENT_KEY",
        "staging": "GUILDGATE_PRODUCT_ENVIRONMENT_KEY",
        "evals": "GUILDGATE_EVALS_ENVIRONMENT_KEY",
    }
    values = {var: keys[name] for name, var in env_vars.items()}
    if write:
        print(f"\nWrote environment keys to {write_env(values)}")
    else:
        print("\nAdd to .env (or rerun with --write-env):")
        for var, value in values.items():
            print(f"  {var}={value}")
    return values


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up a Flagsmith project for Guildgate.")
    parser.add_argument("--write-env", action="store_true", help="write the keys into .env")
    parser.add_argument(
        "--webhook-url",
        help="create staging + production webhooks to this URL, e.g. "
        "http://guildgate.internal:8080/webhooks/flagsmith or https://<host>/webhooks/flagsmith",
    )
    args = parser.parse_args()
    asyncio.run(run(args.write_env, args.webhook_url))


if __name__ == "__main__":
    main()
