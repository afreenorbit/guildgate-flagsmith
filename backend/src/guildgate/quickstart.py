"""One-command setup: from an empty self-hosted Flagsmith to a working Guildgate.

Runs once, as the ``guildgate-init`` container of ``docker-compose.quickstart.yml``:

1. waits for Flagsmith to be healthy;
2. if no Admin API key is configured, creates a local admin user, an organisation, a
   project and an Admin API key (a *fresh, local* Flagsmith only);
3. runs the normal bootstrap: environments, Guildgate's control flags, demo flags,
   segments, and webhooks from staging and production to Guildgate;
4. generates the agent API token, a Release Captain approver token and the webhook
   secret;
5. writes everything to ``/data/quickstart.env``, which Guildgate reads on start.

It is idempotent: values already in the file (or in the environment) are kept, so
running it again only fills in what is missing.

    docker compose -f docker-compose.quickstart.yml up -d
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path

import httpx

ENV_FILE = Path(os.environ.get("GUILDGATE_QUICKSTART_ENV", "/data/quickstart.env"))
WEBHOOK_URL = "http://guildgate.internal:8080/webhooks/flagsmith"
ADMIN_EMAIL = "admin@guildgate.local"


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by guildgate.quickstart. Keep it private: it holds credentials."]
    lines += [f"{key}={value}" for key, value in sorted(values.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def wait_for_flagsmith(base: str, timeout: float = 300) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(f"{base}/health", timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"Flagsmith at {base} did not become healthy in {timeout:.0f}s")
        time.sleep(3)


def create_admin(base: str, email: str = ADMIN_EMAIL) -> dict[str, str]:
    """Sign up the first user on a fresh local Flagsmith, then create an organisation, a
    project and an Admin API key. Returns the values to store."""
    password = secrets.token_urlsafe(18)
    with httpx.Client(base_url=base, timeout=30) as http:
        r = http.post(
            "/api/v1/auth/users/",
            json={
                "email": email,
                "password": password,
                "re_password": password,
                "first_name": "Guildgate",
                "last_name": "Admin",
            },
        )
        if r.status_code >= 400:
            raise SystemExit(
                f"Could not create the admin user ({r.status_code}): {r.text}\n"
                "If this Flagsmith already has users, set GUILDGATE_FLAGSMITH_ADMIN_KEY and "
                "GUILDGATE_FLAGSMITH_PROJECT_ID in .env instead."
            )
        http.headers["Authorization"] = f"Token {r.json()['key']}"
        org = http.post("/api/v1/organisations/", json={"name": "Guildgate"})
        org = org.raise_for_status().json()
        project = http.post(
            "/api/v1/projects/", json={"name": "Guildgate demo", "organisation": org["id"]}
        )
        project = project.raise_for_status().json()
        key = http.post(
            f"/api/v1/organisations/{org['id']}/master-api-keys/",
            json={"name": "guildgate", "is_admin": True},
        )
        key = key.raise_for_status().json()
    return {
        "GUILDGATE_LOCAL_ADMIN_EMAIL": email,
        "GUILDGATE_LOCAL_ADMIN_PASSWORD": password,
        "GUILDGATE_FLAGSMITH_ADMIN_KEY": key["key"],
        "GUILDGATE_FLAGSMITH_PROJECT_ID": str(project["id"]),
    }


def generated_secrets(values: dict[str, str]) -> dict[str, str]:
    """Tokens Guildgate needs, generated once. The approver token belongs to a Release
    Captain (user id 1 in the console) and is separate from the agent's API token."""
    out = {}
    if not (values.get("GUILDGATE_API_TOKEN") or os.environ.get("GUILDGATE_API_TOKEN")):
        out["GUILDGATE_API_TOKEN"] = secrets.token_urlsafe(24)
    if not (values.get("GUILDGATE_APPROVER_TOKENS") or os.environ.get("GUILDGATE_APPROVER_TOKENS")):
        out["GUILDGATE_APPROVER_TOKENS"] = json.dumps({secrets.token_urlsafe(24): 1})
    if not (
        values.get("GUILDGATE_FLAGSMITH_WEBHOOK_SECRET")
        or os.environ.get("GUILDGATE_FLAGSMITH_WEBHOOK_SECRET")
    ):
        out["GUILDGATE_FLAGSMITH_WEBHOOK_SECRET"] = secrets.token_urlsafe(24)
    return out


def main() -> None:
    base = os.environ.get("GUILDGATE_FLAGSMITH_URL", "http://flagsmith:8000").rstrip("/")
    values = read_env(ENV_FILE)
    print(f"Waiting for Flagsmith at {base} ...")
    wait_for_flagsmith(base)

    if not (
        os.environ.get("GUILDGATE_FLAGSMITH_ADMIN_KEY")
        or values.get("GUILDGATE_FLAGSMITH_ADMIN_KEY")
    ):
        print("No Admin API key configured: creating a local admin, organisation and project.")
        values |= create_admin(base)
        write_env(ENV_FILE, values)  # save credentials before anything else can fail
    values |= generated_secrets(values)
    write_env(ENV_FILE, values)

    # The bootstrap reads Settings, which read ENV_FILE as well as the environment.
    for key, value in values.items():
        os.environ.setdefault(key, value)
    from guildgate import bootstrap
    from guildgate.config import get_settings

    get_settings.cache_clear()
    keys = asyncio.run(bootstrap.run(write=False, webhook_url=WEBHOOK_URL))
    values |= keys
    write_env(ENV_FILE, values)

    approver = next(iter(json.loads(values.get("GUILDGATE_APPROVER_TOKENS", "{}")) or {}), "")
    print(
        "\nGuildgate quickstart is ready.\n"
        f"  Flagsmith dashboard : http://localhost:{os.environ.get('FLAGSMITH_PORT', '8000')}"
        f"  (sign in as {values.get('GUILDGATE_LOCAL_ADMIN_EMAIL', 'your admin')})\n"
        f"  Guildgate console   : http://localhost:{os.environ.get('GUILDGATE_PORT', '8080')}\n"
        "  Credentials and tokens: /data/quickstart.env in the guildgate-data volume.\n"
        "  Read them with:  docker compose -f docker-compose.quickstart.yml run --rm "
        "guildgate-init cat /data/quickstart.env\n"
        + ("  A Release Captain approver token was generated.\n" if approver else "")
    )


if __name__ == "__main__":
    main()
