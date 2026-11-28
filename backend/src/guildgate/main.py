"""Run the Discord bot and the HTTP server in one process.

Without ``GUILDGATE_DISCORD_TOKEN`` only the HTTP server runs (webhooks, demo page and,
with ``GUILDGATE_API_TOKEN``, the Steward HTTP API), so the backend can be tested before
the Discord app exists.
"""

from __future__ import annotations

import asyncio
import logging

import uvicorn

from guildgate.bot.client import GuildgateBot
from guildgate.changelog import ChangeLog
from guildgate.config import get_settings
from guildgate.quest import QuestExperiment, QuestProgress
from guildgate.rolesync import ProductFlags
from guildgate.server import create_app
from guildgate.steward import Steward

log = logging.getLogger("guildgate")


async def run() -> None:
    settings = get_settings()
    steward = Steward.from_settings(settings)
    product_flags = (
        ProductFlags(settings.product_environment_key, settings.flagsmith_url)
        if settings.product_environment_key
        else None
    )
    quest = (
        QuestExperiment(
            settings.product_environment_key,
            settings.flagsmith_url,
            QuestProgress(settings.database_path),
        )
        if settings.product_environment_key
        else None
    )
    bot = GuildgateBot(steward, product_flags, quest) if settings.discord_token else None
    changelog = ChangeLog(settings.database_path)
    if bot is not None:
        bot.changelog = changelog
    app = create_app(
        webhook_secret=settings.flagsmith_webhook_secret,
        bot=bot,
        product_flags=product_flags,
        steward=steward,
        api_token=settings.api_token,
        approver_tokens=settings.approver_tokens,
        changelog=changelog,
        quest=quest,
        audit_ignore_prefixes=settings.audit_ignore_prefixes,
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=settings.http_host, port=settings.http_port, log_level="info")
    )
    if bot is None:
        log.warning("GUILDGATE_DISCORD_TOKEN not set: running the HTTP server only")
        await server.serve()
        return
    try:
        async with bot:
            await asyncio.gather(bot.start(settings.discord_token), server.serve())
    finally:
        if quest is not None:
            quest.close()  # send buffered experiment events before exiting


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(run())


if __name__ == "__main__":
    main()
