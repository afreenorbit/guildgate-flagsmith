"""Runtime configuration, read from environment variables (or a `.env` file)."""

import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # The last file wins. /data/quickstart.env is written by guildgate.quickstart
        # (docker-compose.quickstart.yml); missing files are ignored.
        env_file=(
            ".env",
            "../.env",
            os.environ.get("GUILDGATE_QUICKSTART_ENV", "/data/quickstart.env"),
        ),
        env_prefix="GUILDGATE_",
        extra="ignore",
        # Blank lines in .env (e.g. GUILDGATE_DISCORD_GUILD_ID=) mean "use the default".
        env_ignore_empty=True,
    )

    # --- Flagsmith (self-hosted) -------------------------------------------------
    flagsmith_url: str = Field(
        default="http://localhost:8000",
        description="Base URL of the self-hosted Flagsmith instance, without /api/v1.",
    )
    flagsmith_admin_key: str = Field(
        default="",
        description="Organisation Admin API key (Organisation settings > API keys).",
        repr=False,  # keep secrets out of logs and test output
    )
    flagsmith_project_id: int = Field(default=0, description="The project Guildgate manages.")

    # Server-side SDK key of the environment that controls Guildgate itself
    # (kill switch, autonomy, allowed actions, planner strategy).
    control_environment_key: str = ""

    # Server-side SDK key of the environment used for the agent-evals experiment.
    evals_environment_key: str = ""

    # Server-side SDK key of the product environment whose identities mirror Discord
    # members (role sync and the demo app).
    product_environment_key: str = ""

    # Environments the agent may touch, by name. Anything else is refused.
    managed_environments: list[str] = ["staging", "production"]
    protected_environments: list[str] = ["production"]
    # "Promote to production": a change applied and tested in promote_from is copied to promote_to.
    promote_from: str = "staging"
    promote_to: str = "production"

    # --- Claude -------------------------------------------------------------------
    # "auto" picks Groq when only GROQ_API_KEY is set, otherwise Anthropic.
    llm_provider: str = "auto"  # auto | anthropic | groq
    groq_api_key: str = Field(default="", validation_alias="GROQ_API_KEY", repr=False)
    groq_model: str = "openai/gpt-oss-120b"
    # Read from ANTHROPIC_API_KEY (no GUILDGATE_ prefix), so .env works locally too.
    anthropic_api_key: str = Field(default="", validation_alias="ANTHROPIC_API_KEY", repr=False)
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"

    # --- Discord ------------------------------------------------------------------
    discord_token: str = Field(default="", repr=False)
    discord_guild_id: int = 0
    # Members holding this role can approve plans.
    discord_approver_role: str = "Release Captain"
    # Channel that receives receipts and flag-change notifications.
    discord_audit_channel_id: int = 0
    # Discord role name -> Flagsmith trait key, synced onto each member's identity.
    discord_role_traits: dict[str, str] = {
        "Beta Tester": "beta_tester",
        "Supporter": "supporter",
        "Staff": "staff",
    }

    # Member experiment: members with any of these roles (the team running the test)
    # see the quest but are left out of the reported result. Bots are always excluded.
    experiment_excluded_roles: list[str] = ["Release Captain"]
    # Flags whose names start with these are automated-test flags: not logged or posted.
    audit_ignore_prefixes: list[str] = ["live_"]

    # --- HTTP server --------------------------------------------------------------
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    flagsmith_webhook_secret: str = Field(default="", repr=False)
    # Enables the /api Steward endpoints when set. Send as "Authorization: Bearer <token>".
    api_token: str = Field(default="", repr=False)
    # Human approvers for the console and HTTP API: {"<token>": <discord user id>}. Sent as
    # "X-Guildgate-Approver: <token>". The API token above can never approve; with this
    # empty, plans can only be approved in Discord (role-checked).
    approver_tokens: dict[str, int] = Field(default_factory=dict, repr=False)

    # --- Storage ------------------------------------------------------------------
    database_path: str = "guildgate.sqlite3"


@lru_cache
def get_settings() -> Settings:
    return Settings()
