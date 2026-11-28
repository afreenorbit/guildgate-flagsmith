"""Local development only: create a test admin, organisation, project and Admin API key
on a *fresh local* Flagsmith, and write them into ../.env (git-ignored).

    uv run python scripts/dev_setup.py            # against http://localhost:8000

On your real server, do these steps in the dashboard instead (see docs/SETUP.md).
"""

from __future__ import annotations

import re
import secrets
import sys
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def set_env(values: dict[str, str]) -> None:
    text = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    for key, value in values.items():
        line = f"{key}={value}"
        if re.search(rf"^{key}=.*$", text, flags=re.M):
            text = re.sub(rf"^{key}=.*$", line, text, flags=re.M)
        else:
            text += f"\n{line}"
    ENV_PATH.write_text(text.strip() + "\n", encoding="utf-8")


def main() -> None:
    if not BASE.startswith(("http://localhost", "http://127.0.0.1")):
        raise SystemExit("dev_setup.py is for a local Flagsmith only.")
    email = "admin@guildgate.test"
    password = secrets.token_urlsafe(18)
    with httpx.Client(base_url=BASE, timeout=30) as http:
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
            raise SystemExit(f"signup failed ({r.status_code}): {r.text}")
        token = r.json()["key"]
        http.headers["Authorization"] = f"Token {token}"
        # Save credentials straight away, so a later failure doesn't lose them.
        set_env({"GUILDGATE_LOCAL_ADMIN_EMAIL": email, "GUILDGATE_LOCAL_ADMIN_PASSWORD": password})

        org = (
            http.post("/api/v1/organisations/", json={"name": "Guildgate"})
            .raise_for_status()
            .json()
        )
        project = (
            http.post(
                "/api/v1/projects/", json={"name": "Guildgate demo", "organisation": org["id"]}
            )
            .raise_for_status()
            .json()
        )
        key = (
            http.post(
                f"/api/v1/organisations/{org['id']}/master-api-keys/",
                json={"name": "guildgate", "is_admin": True},
            )
            .raise_for_status()
            .json()
        )

    set_env(
        {
            "GUILDGATE_FLAGSMITH_ADMIN_KEY": key["key"],
            "GUILDGATE_FLAGSMITH_PROJECT_ID": str(project["id"]),
        }
    )
    print(f"organisation {org['id']}, project {project['id']}; credentials written to {ENV_PATH}")


if __name__ == "__main__":
    main()
