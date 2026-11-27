# Upstream PR: native Discord integration for Flagsmith

**Status:** opened as [Flagsmith/flagsmith#9150](https://github.com/Flagsmith/flagsmith/pull/9150)
on 27 November 2026, from `afreenorbit/flagsmith:feat/discord-integration`, rebased on the
latest `main`. The plan below is how it was designed.

**Goal:** a first-party Discord integration in the open-source Flagsmith API. Audit
events (flag changes, segment changes and so on) are posted to a Discord channel through
a Discord webhook URL. It works like the existing Datadog and Slack integrations, but
needs no Discord bot. Track 03 evidence: it's reusable by every self-hoster.

There is no Discord integration in `api/integrations/` today, and no open issue asking
for one. The closest prior art is Slack (`api/integrations/slack/`) and the audit-event
integrations (`datadog`, `new_relic`, `dynatrace`, `grafana`). They're wired up in
`api/audit/signals/__init__.py`.

## Status

Implemented on branch `feat/discord-integration` in the Flagsmith checkout, **not committed
or opened as a PR**. `api/integrations/discord/` (model, wrapper, serializer, view,
migration), wired in `audit/signals/__init__.py`, `projects/urls.py` and `INSTALLED_APPS`.
21 unit tests pass with 100% coverage of the new app; ruff and mypy are clean. Embeds
never ping (`allowed_mentions: {parse: []}`), titles are clipped to Discord's 256 characters,
and only `https://discord.com/api/webhooks/<id>/<token>` URLs are accepted.

## Historical end-to-end verification (not repeated in the current test pass)

Still on `feat/discord-integration`, **not committed or pushed**.

- Added the dashboard entry (`frontend/common/stores/default-flags.ts`), the
  Discord logo (`frontend/web/static/images/integrations/discord.svg`, from Simple Icons,
  CC0, in Discord blurple), the docs page
  (`docs/docs/third-party-integrations/project-management/discord.md`, plus a card in the
  integrations index), and a structured `discord.webhook.failed` warning when Discord
  rejects a post (for example a deleted webhook), with a test.
- API: 90 tests (Discord + audit) pass, 100% coverage of `integrations/discord`, mypy
  strict and ruff clean, `makemigrations --check` clean. Frontend: ESLint clean on the
  changed file; `npm run typecheck` reports the same 864 errors with and without the
  change. Docs: Prettier clean.
- **End to end:** the `oss-unified` image was built from the branch and run as this
  stack's Flagsmith (`FLAGSMITH_IMAGE=flagsmith/flagsmith:discord-integration`). The
  migration applied to existing data. In the dashboard: Integrations → Discord → pasted
  a channel webhook URL → "Discord integration added". Creating, toggling and deleting a
  feature posted embeds to #audit through the webhook (screenshots in the demo).

### Notes for the PR description

1. **Self-hosted dashboards read `integration_data` from Flagsmith's own "Self Hosted
   Defaults" environment** (`frontend/env/project_selfhosted.js`), so the new
   `default-flags.ts` entry is only a fallback. Maintainers must also add the `discord`
   entry to that remote flag, or the card won't show for self-hosters. (Verified: with
   `FLAGSMITH_ON_FLAGSMITH_API_KEY`/`_URL` pointing at the instance itself, the defaults
   apply and the card appears.)
2. Deleting a feature posts one message per environment, because Flagsmith writes one
   audit record per environment. That matches the other audit-log integrations.
3. Changes made with an Admin API key show "By: system", from `author_identifier`.



- Project-level configuration: a Discord **webhook URL**, like Datadog's per-project config.
- On each audit log record, post an embed with the log text, environment and author.
- No OAuth, no bot, no channel picker. Discord's channel webhook URL is the whole setup.

## Files (following `integrations/datadog/`)

```
api/integrations/discord/
  __init__.py
  apps.py              # app config
  models.py            # DiscordConfiguration(IntegrationsModel): project 1:1, webhook_url (NoSSRFURLField)
  discord.py           # DiscordWrapper(AbstractBaseEventIntegrationWrapper):
                       #   generate_event_data(audit_log) -> {"embeds": [...]}
                       #   _track_event(event) -> POST webhook_url
  serializers.py
  views.py             # project-scoped CRUD viewset, like DataDog's
  migrations/0001_initial.py   # named, not auto-named
api/audit/signals/__init__.py  # add a send-to-discord receiver, like the Datadog one
api/projects/urls.py           # register the route
api/tests/unit/integrations/discord/test_unit_discord.py
api/tests/integration/...      # API create/update/delete
docs/docs/third-party-integrations/discord.md
frontend: integration card + icon, if time
```

## Follow the repo rules (from `api/README.md`)

- 100% diff test coverage; test names `test_{subject}__{condition}__{expected}`;
  Given/When/Then.
- Mypy strict, with no new `# type: ignore` without a reason.
- Name the migration on purpose (`make docker-up django-make-migrations`).
- Structured log event on configuration, for example `logger.info("configuration.created", project__id=...)`
  with `structlog.get_logger("discord")`.
- British English in docs.

## PR text outline

- **Why:** many open-source communities and self-hosters run on Discord; today they need
  a custom webhook bridge.
- **What:** a per-project Discord webhook audit integration.
- **How tested:** unit tests for the payload and the HTTP call (mocked), plus an
  integration test for the CRUD endpoint.
- Screenshot of an embed in Discord.
