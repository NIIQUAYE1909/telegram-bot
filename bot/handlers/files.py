"""File management commands, interactive inline browser, and upload-to-save."""

from __future__ import annotations

import html
import shutil
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import Config
from bot.database import Database
from bot.downloader import unique_destination
from bot.security import (
    PathTraversalError,
    format_bytes,
    resolve_safe_path,
    sanitize_filename,
    to_rel_posix,
)

router = Router(name="files")

_PAGE_SIZE = 8


class _PathRegistry:
    """Short integer token registry so inline callback_data stays under 64 bytes."""

    def __init__(self) -> None:
        self._path_to_id: dict[str, int] = {"": 0}
        self._id_to_path: dict[int, str] = {0: ""}
        self._next_id = 1

    def token(self, rel_path: str) -> int:
        if rel_path in self._path_to_id:
            return self._path_to_id[rel_path]
        tok = self._next_id
        self._next_id += 1
        self._path_to_id[rel_path] = tok
        self._id_to_path[tok] = rel_path
        return tok

    def resolve(self, token: int) -> str | None:
        return self._id_to_path.get(token)


_folder_tokens = _PathRegistry()


def _split_two_args(raw: str) -> tuple[str, str] | None:
    parts = raw.strip().split(maxsplit=1)
    if len(parts) != 2:
        return None
    return parts[0], parts[1]


async def _build_browser_view(
    rel_dir: str,
    page: int,
    config: Config,
    db: Database,
) -> tuple[str, InlineKeyboardMarkup]:
    target_dir = resolve_safe_path(config.storage_root, rel_dir)
    if not target_dir.exists() or not target_dir.is_dir():
        target_dir = config.storage_root
        rel_dir = ""

    entries = sorted(
        (p for p in target_dir.iterdir() if not p.name.endswith(".part")),
        key=lambda p: (not p.is_dir(), p.name.lower()),
    )

    total = len(entries)
    total_pages = max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    page_items = entries[page * _PAGE_SIZE : (page + 1) * _PAGE_SIZE]

    display_dir = f"/{rel_dir}" if rel_dir else "/"
    header = (
        f"📂 <b>Directory:</b> <code>{html.escape(display_dir)}</code>\n"
        f"<i>{total} item(s) — Page {page + 1}/{total_pages}</i>"
    )

    buttons: list[list[InlineKeyboardButton]] = []
    for item in page_items:
        item_rel = to_rel_posix(config.storage_root, item)
        if item.is_dir():
            tok = _folder_tokens.token(item_rel)
            buttons.append(
                [InlineKeyboardButton(text=f"📁 {item.name}", callback_data=f"br:dir:{tok}:0")]
            )
        else:
            size = item.stat().st_size
            rec = await db.get_file_by_path(item_rel)
            if rec is None:
                rec = await db.upsert_file(item_rel, size)
            label = f"📄 {item.name} ({format_bytes(size)})"
            if len(label) > 55:
                label = label[:52] + "..."
            buttons.append(
                [InlineKeyboardButton(text=label, callback_data=f"br:file:{rec.id}")]
            )

    nav_row: list[InlineKeyboardButton] = []
    if rel_dir:
        parent_rel = Path(rel_dir).parent.as_posix()
        if parent_rel == ".":
            parent_rel = ""
        parent_tok = _folder_tokens.token(parent_rel)
        nav_row.append(InlineKeyboardButton(text="⬆️ Up", callback_data=f"br:dir:{parent_tok}:0"))

    cur_tok = _folder_tokens.token(rel_dir)
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(text="◀️ Prev", callback_data=f"br:dir:{cur_tok}:{page - 1}")
        )
    if page + 1 < total_pages:
        nav_row.append(
            InlineKeyboardButton(text="Next ▶️", callback_data=f"br:dir:{cur_tok}:{page + 1}")
        )
    nav_row.append(
        InlineKeyboardButton(text="🔄", callback_data=f"br:dir:{cur_tok}:{page}")
    )
    buttons.append(nav_row)

    return header, InlineKeyboardMarkup(inline_keyboard=buttons)


@router.message(Command("files", "ls"))
async def cmd_files(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
) -> None:
    """Open interactive file browser at STORAGE_ROOT or a relative subfolder."""
    rel_dir = (command.args or "").strip().strip("/")
    try:
        resolved = resolve_safe_path(config.storage_root, rel_dir)
    except PathTraversalError:
        await message.answer("⛔ Invalid path.")
        return

    if not resolved.exists() or not resolved.is_dir():
        await message.answer(
            f"❌ Folder not found: <code>{html.escape(rel_dir)}</code>",
            parse_mode="HTML",
        )
        return

    clean_rel = to_rel_posix(config.storage_root, resolved)
    text, markup = await _build_browser_view(clean_rel, 0, config, db)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(lambda c: (c.data or "").startswith("br:dir:"))
async def cb_browse_dir(
    callback: CallbackQuery,
    config: Config,
    db: Database,
) -> None:
    """Navigate folders or pages in the inline file browser."""
    assert callback.data is not None
    parts = callback.data.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer("Invalid browser state.", show_alert=True)
        return

    tok, page_str = int(parts[2]), int(parts[3])
    rel_dir = _folder_tokens.resolve(tok)
    if rel_dir is None:
        rel_dir = ""

    text, markup = await _build_browser_view(rel_dir, page_str, config, db)
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(lambda c: (c.data or "").startswith("br:file:"))
async def cb_file_detail(
    callback: CallbackQuery,
    config: Config,
    db: Database,
) -> None:
    """Show file metadata and actions (Send, Delete, Back)."""
    assert callback.data is not None
    raw_id = callback.data.removeprefix("br:file:")
    if not raw_id.isdigit():
        await callback.answer("Invalid file ID.", show_alert=True)
        return
    file_id = int(raw_id)
    rec = await db.get_file_by_id(file_id)
    if rec is None:
        await callback.answer("File not found in index.", show_alert=True)
        return

    parent_rel = Path(rec.rel_path).parent.as_posix()
    if parent_rel == ".":
        parent_rel = ""
    parent_tok = _folder_tokens.token(parent_rel)

    text = (
        f"📄 <b>{html.escape(rec.name)}</b>\n"
        f"• ID: <code>#{rec.id}</code>\n"
        f"• Path: <code>{html.escape(rec.rel_path)}</code>\n"
        f"• Size: <b>{format_bytes(rec.size_bytes)}</b>\n"
        f"• Type: <code>{html.escape(rec.mime_type)}</code>\n"
        f"• Tags: <i>{html.escape(rec.tags or 'none')}</i>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⬇️ Send to Chat", callback_data=f"doc:send:{rec.id}"),
                InlineKeyboardButton(text="🗑️ Delete", callback_data=f"br:askdel:{rec.id}"),
            ],
            [InlineKeyboardButton(text="⬅️ Back to Folder", callback_data=f"br:dir:{parent_tok}:0")],
        ]
    )
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(lambda c: (c.data or "").startswith("br:askdel:"))
async def cb_ask_delete(callback: CallbackQuery) -> None:
    """Ask confirmation before deleting a file."""
    assert callback.data is not None
    raw_id = callback.data.removeprefix("br:askdel:")
    if not raw_id.isdigit():
        await callback.answer("Invalid file ID.", show_alert=True)
        return
    file_id = int(raw_id)
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Confirm Delete", callback_data=f"br:del:{file_id}"),
                InlineKeyboardButton(text="❌ Cancel", callback_data=f"br:file:{file_id}"),
            ]
        ]
    )
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=markup)


@router.callback_query(lambda c: (c.data or "").startswith("br:del:"))
async def cb_confirm_delete(
    callback: CallbackQuery,
    config: Config,
    db: Database,
) -> None:
    """Delete a file from disk and SQLite index."""
    assert callback.data is not None
    raw_id = callback.data.removeprefix("br:del:")
    if not raw_id.isdigit():
        await callback.answer("Invalid file ID.", show_alert=True)
        return
    file_id = int(raw_id)
    rec = await db.get_file_by_id(file_id)
    if rec is None:
        await callback.answer("Already deleted.", show_alert=True)
        return

    path = resolve_safe_path(config.storage_root, rec.rel_path)
    if path.exists() and path.is_file():
        path.unlink()
    await db.delete_file_by_path(rec.rel_path)

    parent_rel = Path(rec.rel_path).parent.as_posix()
    if parent_rel == ".":
        parent_rel = ""

    await callback.answer("File deleted.")
    if isinstance(callback.message, Message):
        text, markup = await _build_browser_view(parent_rel, 0, config, db)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.message(Command("mkdir"))
async def cmd_mkdir(message: Message, command: CommandObject, config: Config) -> None:
    """Create a directory inside STORAGE_ROOT."""
    rel = (command.args or "").strip()
    if not rel:
        await message.answer("Usage: `/mkdir <folder_path>`", parse_mode="Markdown")
        return

    try:
        target = resolve_safe_path(config.storage_root, rel)
    except PathTraversalError:
        await message.answer("⛔ Invalid folder path.")
        return

    target.mkdir(parents=True, exist_ok=True)
    created = html.escape(to_rel_posix(config.storage_root, target))
    await message.answer(f"📁 Created folder <code>{created}</code>", parse_mode="HTML")


@router.message(Command("mv"))
async def cmd_mv(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
) -> None:
    """Move or rename a file or folder inside STORAGE_ROOT."""
    pair = _split_two_args(command.args or "")
    if pair is None:
        await message.answer("Usage: `/mv <source_path> <dest_path>`", parse_mode="Markdown")
        return

    src_raw, dst_raw = pair
    try:
        src = resolve_safe_path(config.storage_root, src_raw)
        dst = resolve_safe_path(config.storage_root, dst_raw)
    except PathTraversalError:
        await message.answer("⛔ Path escapes storage root.")
        return

    if src == config.storage_root or not src.exists():
        await message.answer(
            f"❌ Source not found: <code>{html.escape(src_raw)}</code>",
            parse_mode="HTML",
        )
        return

    if dst.exists() and dst.is_dir():
        dst = dst / src.name
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)

    shutil.move(str(src), str(dst))
    await db.sync_from_disk(config.storage_root)
    src_rel = html.escape(to_rel_posix(config.storage_root, src))
    dst_rel = html.escape(to_rel_posix(config.storage_root, dst))
    await message.answer(
        f"✅ Moved <code>{src_rel}</code> → <code>{dst_rel}</code>",
        parse_mode="HTML",
    )


@router.message(Command("rm"))
async def cmd_rm(
    message: Message,
    command: CommandObject,
    config: Config,
    db: Database,
) -> None:
    """Delete a file inside STORAGE_ROOT."""
    rel = (command.args or "").strip()
    if not rel:
        await message.answer("Usage: `/rm <file_path>`", parse_mode="Markdown")
        return

    try:
        target = resolve_safe_path(config.storage_root, rel)
    except PathTraversalError:
        await message.answer("⛔ Invalid path.")
        return

    if not target.exists():
        await message.answer(
            f"❌ File not found: <code>{html.escape(rel)}</code>",
            parse_mode="HTML",
        )
        return
    if target.is_dir():
        await message.answer("⚠️ `/rm` only deletes files. Use the filesystem for non-empty directories.")
        return

    rel_posix = to_rel_posix(config.storage_root, target)
    target.unlink()
    await db.delete_file_by_path(rel_posix)
    await message.answer(
        f"🗑️ Deleted <code>{html.escape(rel_posix)}</code>",
        parse_mode="HTML",
    )


@router.message(F.document | F.video | F.audio | F.photo)
async def handle_uploaded_media(
    message: Message,
    config: Config,
    db: Database,
) -> None:
    """Save files sent or forwarded to the bot and index them in SQLite."""
    assert message.bot is not None

    if message.document:
        tg_file_id = message.document.file_id
        file_size = message.document.file_size or 0
        raw_name = message.document.file_name or f"doc_{message.message_id}"
        mime = message.document.mime_type
        subfolder = "documents"
    elif message.video:
        tg_file_id = message.video.file_id
        file_size = message.video.file_size or 0
        raw_name = message.video.file_name or f"video_{message.message_id}.mp4"
        mime = message.video.mime_type or "video/mp4"
        subfolder = "movies"
    elif message.audio:
        tg_file_id = message.audio.file_id
        file_size = message.audio.file_size or 0
        raw_name = message.audio.file_name or f"audio_{message.message_id}.mp3"
        mime = message.audio.mime_type or "audio/mpeg"
        subfolder = "downloads"
    elif message.photo:
        largest = message.photo[-1]
        tg_file_id = largest.file_id
        file_size = largest.file_size or 0
        raw_name = f"photo_{message.message_id}.jpg"
        mime = "image/jpeg"
        subfolder = "documents"
    else:
        return

    limit = config.max_bot_download_bytes
    if limit is not None and file_size > limit:
        await message.answer(
            f"⚠️ File is *{format_bytes(file_size)}*, which exceeds the public Bot API download cap "
            f"(*{format_bytes(limit)}*).\n"
            "💡 Either use a Local Bot API Server (`LOCAL_BOT_API_URL`) or send a direct URL with `/download <url>`.",
            parse_mode="Markdown",
        )
        return

    dest_dir = resolve_safe_path(config.storage_root, subfolder)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(raw_name)
    dest_path = unique_destination(dest_dir, safe_name)

    status = await message.answer(
        f"⬇️ Saving <code>{html.escape(dest_path.name)}</code>...",
        parse_mode="HTML",
    )
    tg_file = await message.bot.get_file(tg_file_id)
    assert tg_file.file_path is not None
    await message.bot.download_file(tg_file.file_path, destination=dest_path)

    rel_posix = to_rel_posix(config.storage_root, dest_path)
    tags = (message.caption or "").strip()
    rec = await db.upsert_file(
        rel_path=rel_posix,
        size_bytes=dest_path.stat().st_size,
        mime_type=mime,
        tags=tags,
        telegram_file_id=tg_file_id,
    )

    tag_text = html.escape(rec.tags) if rec.tags else "none (use /tag to add)"
    await status.edit_text(
        f"✅ <b>Saved &amp; indexed!</b>\n"
        f"• ID: <code>#{rec.id}</code>\n"
        f"• Path: <code>{html.escape(rec.rel_path)}</code>\n"
        f"• Size: <b>{format_bytes(rec.size_bytes)}</b>\n"
        f"• Tags: <i>{tag_text}</i>",
        parse_mode="HTML",
    )
