"""Media and direct-URL download commands (/download, /download_to, /jobs, /cancel)."""

from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.database import Database
from bot.downloader import DownloadManager, DownloadProgress
from bot.security import PathTraversalError, UnsafeUrlError, format_bytes

router = Router(name="downloads")


def _progress_bar(downloaded: int, total: int | None) -> str:
    if not total or total <= 0:
        return "⏳ Downloading..."
    pct = min(100.0, (downloaded / total) * 100.0)
    filled = int(pct // 10)
    bar = "█" * filled + "░" * (10 - filled)
    return f"[{bar}] {pct:.1f}%"


def _cancel_markup(job_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛑 Cancel Download", callback_data=f"dl:cancel:{job_id}")]
        ]
    )


async def _queue_download(
    message: Message,
    downloader: DownloadManager,
    target_dir: str,
    url: str,
    custom_name: str | None,
) -> None:
    status_msg = await message.answer(
        f"⏳ Queuing download to <code>{html.escape(target_dir)}/</code>...",
        parse_mode="HTML",
    )

    async def on_progress(p: DownloadProgress) -> None:
        if p.status == "downloading":
            total_str = format_bytes(p.total_bytes) if p.total_bytes else "?"
            speed_str = format_bytes(int(p.speed_bps)) + "/s"
            text = (
                f"⬇️ <b>Job #{p.job_id}</b> → <code>{html.escape(p.rel_path)}</code>\n"
                f"{_progress_bar(p.downloaded_bytes, p.total_bytes)}\n"
                f"{format_bytes(p.downloaded_bytes)} / {total_str} ({speed_str})"
            )
            await status_msg.edit_text(
                text, parse_mode="HTML", reply_markup=_cancel_markup(p.job_id)
            )
        elif p.status == "completed":
            await status_msg.edit_text(
                f"✅ <b>Download Complete (Job #{p.job_id})</b>\n"
                f"• Saved: <code>{html.escape(p.rel_path)}</code>\n"
                f"• Size: <b>{format_bytes(p.downloaded_bytes)}</b>\n"
                "Use /files or /search to access it.",
                parse_mode="HTML",
            )
        elif p.status == "cancelled":
            await status_msg.edit_text(
                f"🛑 <b>Job #{p.job_id} cancelled.</b>", parse_mode="HTML"
            )
        elif p.status == "failed":
            await status_msg.edit_text(
                f"❌ <b>Job #{p.job_id} failed:</b>\n<code>{html.escape(p.error or 'Unknown error')}</code>",
                parse_mode="HTML",
            )

    try:
        job_id = await downloader.enqueue(
            url=url,
            target_dir=target_dir,
            filename=custom_name,
            on_update=on_progress,
        )
    except (UnsafeUrlError, PathTraversalError) as exc:
        await status_msg.edit_text(f"⛔ {html.escape(str(exc))}", parse_mode="HTML")
        return

    await status_msg.edit_text(
        f"📥 <b>Queued Job #{job_id}</b>\nTarget folder: <code>{html.escape(target_dir)}/</code>",
        parse_mode="HTML",
        reply_markup=_cancel_markup(job_id),
    )


@router.message(Command("download"))
async def cmd_download(
    message: Message,
    command: CommandObject,
    downloader: DownloadManager,
) -> None:
    """Queue a direct HTTP(S) media download into `movies/`."""
    args = (command.args or "").strip()
    if not args:
        await message.answer(
            "Usage: `/download <direct_https_url> [custom_filename]`\n"
            "Saves to `movies/` and indexes the file automatically.",
            parse_mode="Markdown",
        )
        return

    parts = args.split(maxsplit=1)
    url = parts[0]
    custom_name = parts[1].strip() if len(parts) > 1 else None
    await _queue_download(message, downloader, "movies", url, custom_name)


@router.message(Command("download_to"))
async def cmd_download_to(
    message: Message,
    command: CommandObject,
    downloader: DownloadManager,
) -> None:
    """Queue a direct HTTP(S) download into a chosen folder inside STORAGE_ROOT."""
    args = (command.args or "").strip()
    parts = args.split(maxsplit=2)
    if len(parts) < 2:
        await message.answer(
            "Usage: `/download_to <folder> <direct_https_url> [custom_filename]`\n"
            "Example: `/download_to documents https://example.com/lecture1.pdf`",
            parse_mode="Markdown",
        )
        return

    folder = parts[0].strip("/")
    url = parts[1]
    custom_name = parts[2].strip() if len(parts) > 2 else None
    await _queue_download(message, downloader, folder, url, custom_name)


@router.message(Command("jobs"))
async def cmd_jobs(message: Message, db: Database) -> None:
    """Display recent background download jobs."""
    jobs = await db.list_download_jobs(limit=12)
    if not jobs:
        await message.answer("📭 No download jobs recorded yet.")
        return

    icons = {
        "queued": "🕒",
        "downloading": "⬇️",
        "completed": "✅",
        "failed": "❌",
        "cancelled": "🛑",
    }
    lines = ["📋 <b>Recent Download Jobs</b>"]
    for job in jobs:
        icon = icons.get(job.status, "•")
        size_info = format_bytes(job.downloaded_bytes)
        if job.total_bytes:
            size_info += f" / {format_bytes(job.total_bytes)}"
        lines.append(
            f"{icon} <b>#{job.id}</b> [{job.status}] <code>{html.escape(job.target_rel_path)}</code> ({size_info})"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    command: CommandObject,
    downloader: DownloadManager,
) -> None:
    """Cancel a queued or running download by job ID."""
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit():
        await message.answer("Usage: `/cancel <job_id>`", parse_mode="Markdown")
        return

    job_id = int(arg)
    await downloader.cancel_job(job_id)
    await message.answer(f"🛑 Cancellation requested for Job `#{job_id}`.", parse_mode="Markdown")


@router.callback_query(lambda c: (c.data or "").startswith("dl:cancel:"))
async def cb_cancel_job(
    callback: CallbackQuery,
    downloader: DownloadManager,
) -> None:
    """Handle inline Cancel Download button."""
    assert callback.data is not None
    job_str = callback.data.removeprefix("dl:cancel:")
    if not job_str.isdigit():
        await callback.answer("Invalid job ID.", show_alert=True)
        return
    await downloader.cancel_job(int(job_str))
    await callback.answer("Cancelling download...")
