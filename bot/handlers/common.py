"""Common utility commands: /start, /help, /whoami, /sync."""

from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.config import Config
from bot.database import Database
from bot.security import format_bytes

router = Router(name="common")


@router.message(Command("start", "help"))
async def cmd_help(message: Message, config: Config) -> None:
    """Show available commands and runtime limits."""
    api_mode = (
        f"Local Bot API (`{config.local_bot_api_url}`)"
        if config.local_bot_api_url
        else "Public Bot API (`api.telegram.org`)"
    )
    dl_limit = (
        "Unlimited"
        if config.max_bot_download_bytes is None
        else format_bytes(config.max_bot_download_bytes)
    )
    text = (
        "📁 *Personal File, Document & Media Bot*\n\n"
        "*Browse & Manage Files*\n"
        "• `/files` or `/ls [folder]` — Interactive file browser\n"
        "• `/mkdir <folder>` — Create folder\n"
        "• `/mv <src> <dst>` — Move or rename file/folder\n"
        "• `/rm <path>` — Delete a file\n"
        "• `/sync` — Re-index files copied directly to disk\n\n"
        "*Documents & Quick Search*\n"
        "• Send any document/video/photo here to save & index it\n"
        "• `/docs` — Recent documents\n"
        "• `/search <query>` — Instant full-text search (name, path, tags)\n"
        "• `/tag <id> <tags...>` — Add searchable tags to a file\n\n"
        "*Media & Direct URL Downloads*\n"
        "• `/download <url> [filename]` — Queue download to `movies/`\n"
        "• `/download_to <folder> <url> [filename]` — Download to specific folder\n"
        "• `/jobs` — Show recent download jobs\n"
        "• `/cancel <job_id>` — Cancel a download\n\n"
        "*Account & Diagnostics*\n"
        "• `/whoami` — Show your Telegram numeric user ID\n\n"
        f"_Mode:_ {api_mode}\n"
        f"_Limits:_ Upload ≤ {format_bytes(config.max_upload_bytes)} | "
        f"Chat Download ≤ {dl_limit}"
    )
    await message.answer(text, parse_mode="Markdown")


@router.message(Command("whoami"))
async def cmd_whoami(message: Message) -> None:
    """Print the caller's numeric Telegram user ID and current chat ID."""
    user = message.from_user
    if user is None:
        return
    username = html.escape(user.username) if user.username else "none"
    await message.answer(
        f"Your Telegram User ID: <code>{user.id}</code>\n"
        f"Username: @{username}\n"
        f"Current Chat ID: <code>{message.chat.id}</code> ({html.escape(message.chat.type)})",
        parse_mode="HTML",
    )


@router.message(Command("sync"))
async def cmd_sync(message: Message, config: Config, db: Database) -> None:
    """Scan STORAGE_ROOT on disk and reconcile the SQLite FTS5 index."""
    indexed, removed = await db.sync_from_disk(config.storage_root)
    await message.answer(
        f"✅ Sync complete.\n"
        f"• Indexed files on disk: *{indexed}*\n"
        f"• Stale entries removed: *{removed}*",
        parse_mode="Markdown",
    )
