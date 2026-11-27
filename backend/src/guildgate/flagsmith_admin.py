"""Thin async client for the Flagsmith Admin API (the bits Guildgate needs).

Flag reads and writes go through Flagsmith's `__future__` flag endpoint, which takes the
whole picture of a flag in one environment (environment default + segment overrides) and
is much easier for an agent to reason about than individual feature-state rows.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from guildgate.models import FlagState, ProjectSnapshot


class FlagsmithError(RuntimeError):
    pass


@dataclass(frozen=True)
class Environment:
    id: int
    name: str
    api_key: str


@dataclass(frozen=True)
class Feature:
    id: int
    name: str
    type: str


@dataclass(frozen=True)
class Segment:
    id: int
    name: str
    rules: list[dict[str, Any]]


class FlagsmithAdmin:
    def __init__(
        self,
        base_url: str,
        admin_key: str,
        project_id: int,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.project_id = project_id
        self._environments: tuple[float, list[Environment]] | None = None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Api-Key {admin_key}"},
            timeout=15.0,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- low level ----------------------------------------------------------------

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self._client.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise FlagsmithError(f"{method} {path} -> {response.status_code}: {response.text}")
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    async def _list(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """Follow DRF pagination (or accept a bare list)."""
        items: list[dict[str, Any]] = []
        next_path: str | None = path
        query: dict[str, Any] | None = {"page_size": 100, **params}
        while next_path:
            data = await self._request("GET", next_path, params=query)
            if isinstance(data, list):
                return data
            items.extend(data.get("results", []))
            next_path = data.get("next")
            query = None  # the `next` URL already carries the query string
        return items

    # --- environments, features, segments -------------------------------------------

    async def environments(self) -> list[Environment]:
        # Environments (and their keys) rarely change; cache them briefly.
        if self._environments and time.monotonic() - self._environments[0] < 60:
            return self._environments[1]
        rows = await self._list("/api/v1/environments/", project=self.project_id)
        environments = [Environment(id=r["id"], name=r["name"], api_key=r["api_key"]) for r in rows]
        self._environments = (time.monotonic(), environments)
        return environments

    async def environment(self, name: str) -> Environment:
        for env in await self.environments():
            if env.name.lower() == name.lower():
                return env
        raise FlagsmithError(f"Unknown environment {name!r}")

    async def features(self) -> list[Feature]:
        rows = await self._list(f"/api/v1/projects/{self.project_id}/features/")
        return [Feature(id=r["id"], name=r["name"], type=r.get("type", "STANDARD")) for r in rows]

    async def feature_rows(self) -> list[dict[str, Any]]:
        """Raw feature rows (type, is_archived, created_date), for the stale-flag finder."""
        return await self._list(f"/api/v1/projects/{self.project_id}/features/")

    async def feature_states(self, environment_id: int) -> list[dict[str, Any]]:
        """Every feature state in an environment, defaults *and* segment overrides, each
        with its `updated_at`. (`/environments/<key>/featurestates/` returns only the
        defaults, which would hide overrides from the stale-flag finder.)"""
        return await self._list("/api/v1/features/featurestates/", environment=environment_id)

    async def set_archived(self, feature_id: int, archived: bool) -> dict[str, Any]:
        return await self._request(
            "PATCH",
            f"/api/v1/projects/{self.project_id}/features/{feature_id}/",
            json={"is_archived": archived},
        )

    async def feature(self, name: str) -> Feature:
        for feature in await self.features():
            if feature.name == name:
                return feature
        raise FlagsmithError(f"Unknown feature {name!r}")

    async def create_feature(self, name: str, description: str = "", **extra: Any) -> Feature:
        row = await self._request(
            "POST",
            f"/api/v1/projects/{self.project_id}/features/",
            json={"name": name, "description": description, **extra},
        )
        return Feature(id=row["id"], name=row["name"], type=row.get("type", "STANDARD"))

    async def delete_feature(self, feature_id: int) -> None:
        await self._request("DELETE", f"/api/v1/projects/{self.project_id}/features/{feature_id}/")

    async def delete_segment(self, segment_id: int) -> None:
        await self._request("DELETE", f"/api/v1/projects/{self.project_id}/segments/{segment_id}/")

    async def segments(self) -> list[Segment]:
        rows = await self._list(f"/api/v1/projects/{self.project_id}/segments/")
        return [Segment(id=r["id"], name=r["name"], rules=r.get("rules", [])) for r in rows]

    async def segment(self, name: str) -> Segment:
        for segment in await self.segments():
            if segment.name == name:
                return segment
        raise FlagsmithError(f"Unknown segment {name!r}")

    async def create_segment(
        self, name: str, conditions: list[dict[str, str]], description: str = ""
    ) -> Segment:
        """Create a segment whose identities match *all* of the given trait conditions."""
        return await self.create_segment_from_rules(
            name, [all_of(conditions)], description=description
        )

    async def create_segment_from_rules(
        self, name: str, rules: list[dict[str, Any]], description: str = ""
    ) -> Segment:
        body = {
            "name": name,
            "description": description,
            "project": self.project_id,
            "rules": [strip_ids(rule) for rule in rules],
        }
        row = await self._request(
            "POST", f"/api/v1/projects/{self.project_id}/segments/", json=body
        )
        return Segment(id=row["id"], name=row["name"], rules=row.get("rules", []))

    # --- flags ----------------------------------------------------------------------

    async def get_flag(self, environment_key: str, feature_id: int) -> dict[str, Any]:
        return await self._request(
            "GET", f"/api/__future__/environments/{environment_key}/features/{feature_id}/"
        )

    async def patch_flag(
        self, environment_key: str, feature_id: int, body: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._request(
            "PATCH",
            f"/api/__future__/environments/{environment_key}/features/{feature_id}/",
            json=body,
        )

    async def put_flag(
        self, environment_key: str, feature_id: int, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Replace a flag's environment default and segment overrides in one call."""
        return await self._request(
            "PUT",
            f"/api/__future__/environments/{environment_key}/features/{feature_id}/",
            json=body,
        )

    async def remove_segment_override(
        self, environment_key: str, feature_id: int, segment_id: int
    ) -> dict[str, Any]:
        return await self._request(
            "DELETE",
            f"/api/__future__/environments/{environment_key}/features/{feature_id}"
            f"/segment-overrides/{segment_id}/",
        )

    # Note: Flagsmith's audit-log API isn't usable with an organisation API key (the
    # /api/v1/audit/ route returns 500, the project route returns nothing), so Guildgate
    # builds its change history from signed environment webhooks instead (changelog.py).

    # --- identities and identity overrides ---------------------------------------------

    async def identity(self, environment_key: str, identifier: str) -> int:
        """Find (or create) an identity by identifier and return its id."""
        path = f"/api/v1/environments/{environment_key}/identities/"
        found = await self._request("GET", path, params={"q": identifier})
        for row in found.get("results", []) if isinstance(found, dict) else found:
            if row.get("identifier") == identifier:
                return row["id"]
        return (await self._request("POST", path, json={"identifier": identifier}))["id"]

    async def identity_overrides(self, environment_key: str, identity_id: int) -> list[dict]:
        data = await self._request(
            "GET", f"/api/v1/environments/{environment_key}/identities/{identity_id}/featurestates/"
        )
        return data.get("results", []) if isinstance(data, dict) else data

    async def set_identity_override(
        self,
        environment_key: str,
        identifier: str,
        feature_id: int,
        *,
        enabled: bool,
        value: str | None = None,
    ) -> dict[str, Any]:
        identity_id = await self.identity(environment_key, identifier)
        base = f"/api/v1/environments/{environment_key}/identities/{identity_id}/featurestates/"
        body = {"feature": feature_id, "enabled": enabled, "feature_state_value": value}
        for override in await self.identity_overrides(environment_key, identity_id):
            if override.get("feature") == feature_id:
                return await self._request("PUT", f"{base}{override['id']}/", json=body)
        return await self._request("POST", base, json=body)

    async def clear_identity_override(
        self, environment_key: str, identifier: str, feature_id: int
    ) -> bool:
        identity_id = await self.identity(environment_key, identifier)
        base = f"/api/v1/environments/{environment_key}/identities/{identity_id}/featurestates/"
        for override in await self.identity_overrides(environment_key, identity_id):
            if override.get("feature") == feature_id:
                await self._request("DELETE", f"{base}{override['id']}/")
                return True
        return False

    # --- webhooks -------------------------------------------------------------------------

    async def ensure_webhook(self, environment_key: str, url: str, secret: str) -> bool:
        """Create an environment webhook to `url` unless one exists. True if created."""
        path = f"/api/v1/environments/{environment_key}/webhooks/"
        hooks = await self._request("GET", path)
        hooks = hooks.get("results", hooks) if isinstance(hooks, dict) else hooks
        if any(h.get("url") == url for h in hooks):
            return False
        await self._request("POST", path, json={"url": url, "enabled": True, "secret": secret})
        return True

    # --- snapshot for the grounded planner -------------------------------------------

    async def snapshot(self, environment_names: list[str]) -> ProjectSnapshot:
        environments = [e for e in await self.environments() if e.name in environment_names]
        features = await self.features()
        segments = await self.segments()
        segment_names = {s.id: s.name for s in segments}

        flags: list[FlagState] = []
        for env in environments:
            for feature in features:
                flag = await self.get_flag(env.api_key, feature.id)
                flags.append(to_flag_state(feature.name, env.name, flag, segment_names))

        return ProjectSnapshot(
            environments=[e.name for e in environments],
            features=[f.name for f in features],
            segments=[{"name": s.name, "rules": summarise_rules(s.rules)} for s in segments],
            flags=flags,
        )


def all_of(conditions: list[dict[str, str]]) -> dict[str, Any]:
    """A Flagsmith rule tree that matches identities satisfying every condition."""
    return {
        "type": "ALL",
        "rules": [{"type": "ANY", "rules": [], "conditions": [c]} for c in conditions],
        "conditions": [],
    }


def strip_ids(rule: dict[str, Any]) -> dict[str, Any]:
    """Copy a rule tree read from the API so it can be posted as part of a new segment."""
    return {
        "type": rule.get("type", "ALL"),
        "rules": [strip_ids(child) for child in rule.get("rules", [])],
        "conditions": [
            {
                k: (None if k == "property" and not v else v)
                for k, v in c.items()
                if k in {"operator", "property", "value"}
            }
            for c in rule.get("conditions", [])
        ],
    }


def to_flag_state(
    feature: str, environment: str, flag: dict[str, Any], segment_names: dict[int, str]
) -> FlagState:
    default = flag.get("environment_default", {})
    value = default.get("value")
    overrides = []
    for override in flag.get("segment_overrides", []):
        segment_id = override.get("segment", {}).get("id")
        override_value = override.get("value")
        overrides.append(
            {
                "segment": segment_names.get(segment_id, str(segment_id)),
                "enabled": override.get("enabled"),
                "value": override_value.get("value") if override_value else None,
                "priority": override.get("priority"),
            }
        )
    return FlagState(
        feature=feature,
        environment=environment,
        enabled=bool(default.get("enabled")),
        value=value.get("value") if value else None,
        segment_overrides=overrides,
    )


def summarise_rules(rules: list[dict[str, Any]]) -> list[str]:
    """Flatten Flagsmith's nested rule tree into readable 'trait OP value' strings."""
    out: list[str] = []

    def walk(rule: dict[str, Any]) -> None:
        for condition in rule.get("conditions", []):
            out.append(
                f"{condition.get('property') or ''} {condition.get('operator')} "
                f"{condition.get('value')}".strip()
            )
        for child in rule.get("rules", []):
            walk(child)

    for rule in rules:
        walk(rule)
    return out
