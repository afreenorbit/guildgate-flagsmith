"""Discord roles -> Flagsmith traits, so a role grant turns a real feature on.

Each Discord member is the Flagsmith identity ``discord:<user id>`` in the product
environment. Configured roles become boolean traits (``beta_tester=true``), which
segments such as "Beta testers" match on. Granting someone the Beta Tester role in
Discord therefore changes what the product shows them on their next flag evaluation.
"""

from __future__ import annotations

import asyncio
from typing import Any


def identity_for(user_id: int) -> str:
    return f"discord:{user_id}"


def traits_for(role_names: set[str], role_traits: dict[str, str]) -> dict[str, bool]:
    """Every configured trait is always sent, so removing a role clears its trait."""
    return {trait: role in role_names for role, trait in role_traits.items()}


class ProductFlags:
    """Flag evaluation for Discord members in the product environment."""

    def __init__(self, environment_key: str, api_url: str) -> None:
        from guildgate.flagsmith_sdk import make_flagsmith

        self._flagsmith = make_flagsmith(environment_key, api_url)

    def _sync(self, user_id: int, traits: dict[str, Any]) -> Any:
        # get_identity_flags upserts the traits on the identity as a side effect.
        return self._flagsmith.get_identity_flags(identity_for(user_id), traits=traits)

    async def sync_member(self, user_id: int, traits: dict[str, Any]) -> None:
        await asyncio.to_thread(self._sync, user_id, traits)

    async def flags_for(self, user_id: int) -> dict[str, dict[str, Any]]:
        flags = await asyncio.to_thread(self._flagsmith.get_identity_flags, identity_for(user_id))
        return {
            flag.feature_name: {"enabled": flag.enabled, "value": flag.value}
            for flag in flags.all_flags()
        }
