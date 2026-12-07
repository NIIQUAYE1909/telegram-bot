"""Router registration for all bot handlers."""

from aiogram import Router

from bot.handlers import common, docs, downloads, files


def create_root_router() -> Router:
    """Create and wire the root aiogram Router."""
    root = Router()
    root.include_router(common.router)
    root.include_router(docs.router)
    root.include_router(downloads.router)
    root.include_router(files.router)
    return root
