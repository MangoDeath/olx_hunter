"""
Entry point — starts the Telegram bot (polling) and the OLX scheduler
in the same asyncio event loop.
"""
import asyncio
import logging

import db
from bot import build_application
from config import setup_logging
from scheduler import run_forever

logger = logging.getLogger(__name__)


async def _main() -> None:
    db.init_db()

    app = build_application()
    bot = app.bot

    async with app:
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True)
        logger.info("Bot started.")

        try:
            await run_forever(bot)
        finally:
            await app.updater.stop()
            await app.stop()


def main() -> None:
    setup_logging()
    logger.info("OLX Hunter starting…")
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        logger.info("Stopped by user.")


if __name__ == "__main__":
    main()
