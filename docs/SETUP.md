# Setup

> On Windows with Application Control (like the dev machine), use
> `uv run python -m guildgate.<module>` instead of the `guildgate-*` commands. On Linux
> servers and in Docker, both forms work.

## Quickstart: one command

```bash
docker compose -f docker-compose.quickstart.yml up -d
```

This brings up a fresh Flagsmith and Guildgate, and the `guildgate-init` container does
steps 1–2 below for you. It writes every credential and token to `/data/quickstart.env`
in the `guildgate-data` volume:

```bash
docker compose -f docker-compose.quickstart.yml run --rm guildgate-init cat /data/quickstart.env
```

For a model and Discord, create `.env.quickstart` next to the compose file with
`ANTHROPIC_API_KEY` (or `GROQ_API_KEY`) and the Discord values from step 4, then run
`docker compose -f docker-compose.quickstart.yml up -d` again. Use different ports with
`FLAGSMITH_PORT=8100 GUILDGATE_PORT=8180`.

The steps below are the manual route, for an existing Flagsmith.

## Approvals outside Discord

The API token (`GUILDGATE_API_TOKEN`) is the agent's credential: the MCP server and the
simulations use it. It can propose, dry-run, read and halt, but it **cannot approve,
reject, revise, resume a halted agent or change autonomy**. Those need a Release
Captain's own token:

```
GUILDGATE_APPROVER_TOKENS={"<long random token>": <the captain's Discord user id>}
```

The token is sent as `X-Guildgate-Approver` (the console has a field for it). The approver
recorded on the receipt comes from the token, never from the request. Leave the setting
empty to allow approvals only in Discord, where the bot checks the approver role.

## 1. Flagsmith (self-hosted)

```bash
cp .env.example .env
docker compose up -d
```

Open http://localhost:8000 (or your server). Create the first admin user, an organisation
and a project, then an Admin API key under **Organisation settings → API keys**. Put the
key and project id in `.env`:

```
GUILDGATE_FLAGSMITH_ADMIN_KEY=...
GUILDGATE_FLAGSMITH_PROJECT_ID=...
```

*Local development shortcut:* `uv run python scripts/dev_setup.py` does all of this
against a **fresh local** Flagsmith and writes the values into `.env`.

## 2. Bootstrap the project

```bash
cd backend
uv sync
uv run python -m guildgate.bootstrap --write-env
```

This creates:
- the environments `staging`, `production`, `guildgate-control` and `evals`;
- the control and demo flags;
- the multivariate `guildgate_planner_strategy` (with variant key `live_state`, enabled in
  `evals` and `guildgate-control`);
- the Discord role segments.

It also writes the environment keys into `.env`, and it's safe to run again.

## 3. The experiment (Track 01)

```bash
uv run python -m guildgate.experiment_setup setup    # warehouse, metrics, experiment
uv run python -m guildgate.experiment_setup start    # when you're ready for the real run
```

See [EXPERIMENT_RERUN.md](EXPERIMENT_RERUN.md).

## 4. Discord application

1. https://discord.com/developers/applications → **New Application** → **Bot**. Copy the
   token into `GUILDGATE_DISCORD_TOKEN`.
2. Under **Privileged Gateway Intents**, turn on **Server Members Intent** (for role sync).
   Message Content isn't needed: messages that mention the bot include their content.
3. OAuth2 → URL generator: scopes `bot`; permissions *Send Messages*, *Embed Links*,
   *Read Message History*. Invite the bot to your server.
4. In the server, create the roles `Release Captain`, `Beta Tester`, `Supporter` and
   `Staff`, and a `#audit` channel. With Developer Mode on, right-click → Copy ID to get
   the guild id and the `#audit` channel id, and put both in `.env`.

## 5. Model provider: Claude or Groq

Set **one** of these in `.env`:

- `ANTHROPIC_API_KEY`: Claude (`claude-opus-5-5`, effort `medium`). Best plan quality;
  about $10 for the full 240-run experiment.
- `GROQ_API_KEY`: Groq (`openai/gpt-oss-120b`), with a free tier at
  https://console.groq.com/keys. The free tier is slow, at about 30 requests and 8K tokens
  a minute, so run the experiment with `--concurrency 1` and expect it to take a couple of
  hours. The SDK retries rate limits automatically.

`GUILDGATE_LLM_PROVIDER=auto` picks Groq when only the Groq key is set. Set it to
`anthropic` or `groq` to force one. The experiment compares *planner strategies*, so
either provider works; just use the same one for the whole run.

## 6. Run Guildgate

```bash
docker compose --profile bot up -d --build
curl http://localhost:8080/healthz      # "discord": true once the token is set
```

In Discord: `@guildgate status`, then
`@guildgate roll out new_onboarding to 20% of beta testers in staging`.

Without a Discord token, Guildgate runs HTTP-only. Set `GUILDGATE_API_TOKEN` to use the
same flow over `/api/plans`; see [TESTING.md](TESTING.md).

## 7. Flagsmith webhooks → change log + Discord #audit

```bash
uv run python -m guildgate.bootstrap --webhook-url http://guildgate.internal:8080/webhooks/flagsmith
# on a server with a public URL:
uv run python -m guildgate.bootstrap --webhook-url https://<your-host>/webhooks/flagsmith
```

This creates webhooks for `staging` and `production`. They feed "what changed in prod
today?", the console's Changes page and `#audit`.

Or create it by hand: **Environment settings → Webhooks**. Use the URL
`http://guildgate.internal:8080/webhooks/flagsmith` inside docker compose, or your public
`https://…/webhooks/flagsmith`, with the same secret as `GUILDGATE_FLAGSMITH_WEBHOOK_SECRET`.

Flagsmith blocks webhooks to private addresses (SSRF protection). The compose file
allows exactly `guildgate.internal` with `SSRF_ALLOWED_HOSTS`. A public HTTPS URL needs
no allow-list.

## 8. The console

Open `http://<host>:8080/` and paste `GUILDGATE_API_TOKEN`. Pages: Overview (agent state
and kill switch), Ask Guildgate (the Discord flow in the browser), Plans (with
before/after receipts), Servers (per-server autonomy), Changes, Experiment, and Members &
demo (role toggles + Questboard).

## 8b. Set up the Discord server

In the server, as the owner or someone with *Manage Server*:

1. `@Guildgate doctor` lists what works and what's missing (Flagsmith, model, Members
   intent, roles, #audit permissions, *Manage Roles*). The same checks are at
   `GET /api/doctor` and `uv run python -m guildgate.doctor`.
2. `@Guildgate setup` creates the missing roles and the #audit channel. Give the bot
   *Manage Roles* first, and keep its role above the roles it manages.
3. `@Guildgate post quest` posts the first-quest card for the member experiment. Members
   in `experiment_excluded_roles` (default: Release Captain) see a preview that isn't counted.

Set `GUILDGATE_DISCORD_GUILD_ID` so the bot ignores every other server.

**Test in staging, then promote.** With `@Guildgate autonomy auto_staging`, low-risk staging
changes apply straight away and the receipt says *Ready to test*, with **Promote to
production** and **Roll back** buttons (or `@Guildgate promote <plan id>`). Promotion copies
the exact staging change, is refused if staging changed since (for example after a
rollback), and always needs a Release Captain's approval. The environment names come from
`GUILDGATE_PROMOTE_FROM` / `GUILDGATE_PROMOTE_TO` (defaults `staging` / `production`).

## 8c. Let coding agents use Guildgate (MCP)

Guildgate ships an MCP server. Agents can propose flag changes, dry-run them and follow
them up; approving, voting and the kill switch stay with people in Discord.

```bash
claude mcp add guildgate -- uv --directory backend run python -m guildgate.mcp_server
```

It reads `GUILDGATE_API_TOKEN` from `.env` and talks to `GUILDGATE_MCP_URL`
(default `http://localhost:8080`). Plans it proposes are posted to #audit, labelled
"Proposed by an AI agent". Check it with `uv run python scripts/smoke_mcp.py`.

## 8d. Community review

Turn on `guildgate_community_review` in the `guildgate-control` environment and set its
value, for example `{"quorum": 25, "approve_share": 0.6}`. Override it per server with
an identity override on `guild:<id>`. To rehearse with hundreds of voters:

```bash
uv run python scripts/simulate_review.py --enable-review --quorum 300 --voters 400
```

## 9. Check everything

See [TESTING.md](TESTING.md). In short: `docker compose --profile test run --rm tests`
should pass. The offline suite alone is `uv run python -m pytest -m "not live"`.
