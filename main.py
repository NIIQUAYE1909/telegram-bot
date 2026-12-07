"""Application entry point for the Telegram File, Document & Media Bot."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from bot.config import Config
from bot.database import Database
from bot.downloader import DownloadManager
from bot.handlers import create_root_router
from bot.security import OwnerOnlyMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    config = Config.from_env()
    config.ensure_directories()

    db = Database(config.db_path)
    await db.init()
    indexed, _ = await db.sync_from_disk(config.storage_root)
    logger.info("Indexed %d existing file(s) under %s", indexed, config.storage_root)

    downloader = DownloadManager(
        storage_root=config.storage_root,
        db=db,
        max_concurrent=config.max_concurrent_downloads,
    )
    await downloader.start()

    session: AiohttpSession | None = None
    if config.local_bot_api_url:
        api = TelegramAPIServer.from_base(config.local_bot_api_url, is_local=True)
        session = AiohttpSession(api=api)

    bot = Bot(token=config.bot_token, session=session)
    dp = Dispatcher()

    owner_mw = OwnerOnlyMiddleware(
        allowed_user_ids=config.allowed_user_ids,
        allowed_chat_ids=config.allowed_chat_ids,
        allow_public=config.allow_public,
    )
    dp.message.outer_middleware(owner_mw)
    dp.callback_query.outer_middleware(owner_mw)

    dp.include_router(create_root_router())

    try:
        logger.info("Starting polling...")
        await dp.start_polling(bot, config=config, db=db, downloader=downloader)
    finally:
        await downloader.stop()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
