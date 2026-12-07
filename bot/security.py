"""Security primitives: owner allowlist middleware, path sandboxing, and URL validation."""

from __future__ import annotations

import ipaddress
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict
from urllib.parse import urlparse

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

logger = logging.getLogger(__name__)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class PathTraversalError(ValueError):
    """Raised when a user-supplied path attempts to escape STORAGE_ROOT."""


class UnsafeUrlError(ValueError):
    """Raised when a download URL fails scheme or host validation."""


def resolve_safe_path(storage_root: Path, relative_path: str) -> Path:
    """Resolve `relative_path` inside `storage_root`, rejecting escapes."""
    root = storage_root.resolve()
    cleaned = relative_path.strip().lstrip("/\\")
    if not cleaned or cleaned == ".":
        return root

    candidate = (root / cleaned).resolve()
    if not candidate.is_relative_to(root):
        raise PathTraversalError(f"Path escapes storage root: {relative_path!r}")
    return candidate


def to_rel_posix(storage_root: Path, path: Path) -> str:
    """Return a clean POSIX-style relative path inside `storage_root`."""
    rel = path.resolve().relative_to(storage_root.resolve())
    posix = rel.as_posix()
    return "" if posix == "." else posix


def sanitize_filename(name: str, fallback: str = "file") -> str:
    """Strip unsafe characters and reserved OS filenames."""
    base = Path(name).name.strip()
    base = _INVALID_FILENAME_CHARS.sub("_", base).strip(". ")
    if not base:
        return fallback

    stem = Path(base).stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        base = f"_{base}"
    return base[:200]


def validate_download_url(url: str) -> str:
    """Validate that a download URL uses HTTP(S) and does not target local/metadata hosts."""
    trimmed = url.strip()
    parsed = urlparse(trimmed)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("Only http:// and https:// URLs are supported.")
    if not parsed.netloc or not parsed.hostname:
        raise UnsafeUrlError("URL is missing a valid hostname.")

    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"}:
        raise UnsafeUrlError("Localhost URLs are blocked for safety.")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return trimmed

    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise UnsafeUrlError(f"Target IP {ip} is blocked for safety.")
    return trimmed


def format_bytes(num_bytes: int) -> str:
    """Format byte counts into human-readable units."""
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


class OwnerOnlyMiddleware(BaseMiddleware):
    """Restricts bot access exclusively to configured ALLOWED_USER_IDS."""

    def __init__(self, allowed_user_ids: frozenset[int]) -> None:
        self.allowed_user_ids = allowed_user_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return None

        if not self.allowed_user_ids:
            if isinstance(event, Message) and (event.text or "").startswith("/whoami"):
                return await handler(event, data)
            if isinstance(event, Message):
                await event.answer(
                    "⚠️ `ALLOWED_USER_IDS` is empty in `.env`.\n"
                    f"Send /whoami to see your ID (`{user.id}`), add it to `.env`, and restart the bot.",
                    parse_mode="Markdown",
                )
            elif isinstance(event, CallbackQuery):
                await event.answer("Bot is locked until ALLOWED_USER_IDS is set.", show_alert=True)
            return None

        if user.id not in self.allowed_user_ids:
            logger.warning("Blocked unauthorized access from user_id=%s", user.id)
            if isinstance(event, CallbackQuery):
                await event.answer("Unauthorized.", show_alert=True)
            return None

        return await handler(event, data)
