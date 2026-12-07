"""Document search, tagging, and smart delivery helpers."""

from __future__ import annotations

import html
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import Config
from bot.database import Database, FileRecord
from bot.security import format_bytes, resolve_safe_path

router = Router(name="docs")


def _file_list_keyboard(records: list[FileRecord]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for rec in records:
        label = f"📄 {rec.name} ({format_bytes(rec.size_bytes)})"
        if len(label) > 55:
            label = label[:52] + "..."
        rows.append(
            [InlineKeyboardButton(text=label, callback_data=f"doc:send:{rec.id}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_indexed_file(
    target_message: Message,
    rec: FileRecord,
    config: Config,
    db: Database,
) -> None:
    """Deliver a file via cached Telegram file_id or from disk within API size caps."""
    disk_path = resolve_safe_path(config.storage_root, rec.rel_path)

    if rec.telegram_file_id:
        try:
            sent = await target_message.answer_document(
                document=rec.telegram_file_id,
                caption=f"📄 {rec.rel_path}",
            )
            if sent.document:
                await db.update_telegram_file_id(rec.rel_path, sent.document.file_id)
            return
        except Exception:
            # Cached file_id may have expired or belong to another bot token; fall back to disk.
            pass

    if not disk_path.exists() or not disk_path.is_file():
        await target_message.answer(
            f"❌ File missing on disk: <code>{html.escape(rec.rel_path)}</code>\nRun /sync to refresh.",
            parse_mode="HTML",
        )
        return

    actual_size = disk_path.stat().st_size
    if actual_size > config.max_upload_bytes:
        await target_message.answer(
            f"⚠️ <b>{html.escape(rec.name)}</b> is <b>{format_bytes(actual_size)}</b>, "
            f"which exceeds the current bot upload limit (<b>{format_bytes(config.max_upload_bytes)}</b>).\n\n"
            f"Local path: <code>{html.escape(str(disk_path))}</code>\n"
            "💡 Tip: Point <code>LOCAL_BOT_API_URL</code> to a self-hosted "
            "<code>telegram-bot-api</code> server to send files up to 2,000 MB.",
            parse_mode="HTML",
        )
        return

    status = await target_message.answer(
        f"⬆️ Uploading <code>{html.escape(rec.name)}</code> ({format_bytes(actual_size)})...",
        parse_mode="HTML",
    )
    sent = await target_message.answer_document(
        document=FSInputFile(disk_path, filename=Path(rec.rel_path).name),
        caption=f"📄 {rec.rel_path}",
    )
    if sent.document:
        await db.update_telegram_file_id(rec.rel_path, sent.document.file_id)
    await status.delete()


@router.message(Command("docs"))
async def cmd_docs(message: Message, db: Database) -> None:
    """List recent documents with one-click download buttons."""
    records = await db.list_recent_files(limit=15, prefix="documents")
    if not records:
        records = await db.list_recent_files(limit=15)

    if not records:
        await message.answer(
            "📭 No indexed documents yet.\n"
            "Send any file to this chat or copy files into `storage/documents/` and run /sync.",
            parse_mode="Markdown",
        )
        return

    lines = ["📚 <b>Recent Documents &amp; Files</b> (tap to retrieve):"]
    for rec in records:
        tag_note = f" — <i>[{html.escape(rec.tags)}]</i>" if rec.tags else ""
        lines.append(
            f"• <code>#{rec.id}</code> <code>{html.escape(rec.rel_path)}</code> "
            f"({format_bytes(rec.size_bytes)}){tag_note}"
        )

    await message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_file_list_keyboard(records),
    )


@router.message(Command("search"))
async def cmd_search(message: Message, command: CommandObject, db: Database) -> None:
    """Search indexed files by filename, path, or tag."""
    query = (command.args or "").strip()
    if not query:
        await message.answer("Usage: `/search <keyword>`", parse_mode="Markdown")
        return

    records = await db.search_files(query, limit=15)
    if not records:
        await message.answer(
            f"🔍 No files matched <code>{html.escape(query)}</code>.",
            parse_mode="HTML",
        )
        return

    lines = [f"🔍 <b>Matches for:</b> <code>{html.escape(query)}</code>"]
    for rec in records:
        tag_note = f" — <i>[{html.escape(rec.tags)}]</i>" if rec.tags else ""
        lines.append(
            f"• <code>#{rec.id}</code> <code>{html.escape(rec.rel_path)}</code> "
            f"({format_bytes(rec.size_bytes)}){tag_note}"
        )

    await message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_file_list_keyboard(records),
    )


@router.message(Command("tag"))
async def cmd_tag(message: Message, command: CommandObject, db: Database) -> None:
    """Assign searchable tags to an indexed file ID."""
    args = (command.args or "").strip()
    parts = args.split(maxsplit=1)
    if len(parts) < 2 or not parts[0].lstrip("#").isdigit():
        await message.answer(
            "Usage: `/tag <file_id> <tag1 tag2 ...>`\nExample: `/tag 4 university os-notes pdf`",
            parse_mode="Markdown",
        )
        return

    file_id = int(parts[0].lstrip("#"))
    tags = parts[1].strip()
    updated = await db.set_tags(file_id, tags)
    if updated is None:
        await message.answer(f"❌ File ID `#{file_id}` not found.", parse_mode="Markdown")
        return

    await message.answer(
        f"🏷️ Updated tags for <code>{html.escape(updated.rel_path)}</code>: "
        f"<i>{html.escape(updated.tags)}</i>",
        parse_mode="HTML",
    )


@router.callback_query(lambda c: (c.data or "").startswith("doc:send:"))
async def cb_send_doc(
    callback: CallbackQuery,
    config: Config,
    db: Database,
) -> None:
    """Handle one-click file retrieval from /docs or /search."""
    assert callback.data is not None
    file_id_str = callback.data.removeprefix("doc:send:")
    if not file_id_str.isdigit():
        await callback.answer("Invalid file ID.", show_alert=True)
        return

    rec = await db.get_file_by_id(int(file_id_str))
    if rec is None:
        await callback.answer("File is no longer indexed.", show_alert=True)
        return

    await callback.answer("Preparing file...")
    if isinstance(callback.message, Message):
        await send_indexed_file(callback.message, rec, config, db)
