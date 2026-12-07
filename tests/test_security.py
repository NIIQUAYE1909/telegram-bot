"""Tests for path sandboxing, filename sanitization, and URL validation."""

from pathlib import Path
from aiogram.types import Message
import pytest

from bot.config import Config
from bot.security import (
    AccessControlMiddleware,
    PathTraversalError,
    UnsafeUrlError,
    format_bytes,
    resolve_safe_path,
    sanitize_filename,
    to_rel_posix,
    validate_download_url,
)


def test_resolve_safe_path_allows_nested_paths(tmp_path: Path) -> None:
    resolved = resolve_safe_path(tmp_path, "documents/notes/os.pdf")
    assert resolved == (tmp_path / "documents" / "notes" / "os.pdf").resolve()
    assert to_rel_posix(tmp_path, resolved) == "documents/notes/os.pdf"


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.txt",
        "documents/../../outside.txt",
        "..\\..\\Windows\\System32",
    ],
)
def test_resolve_safe_path_blocks_traversal(tmp_path: Path, bad_path: str) -> None:
    with pytest.raises(PathTraversalError):
        resolve_safe_path(tmp_path, bad_path)


def test_sanitize_filename_handles_invalid_and_reserved_names() -> None:
    assert sanitize_filename('lecture: "OS" <1>?.pdf') == "lecture_ _OS_ _1__.pdf"
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert sanitize_filename("   ...  ", fallback="default.bin") == "default.bin"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/movie.mp4",
        "http://localhost:8080/video.mp4",
        "http://127.0.0.1/video.mp4",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_validate_download_url_blocks_unsafe_urls(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        validate_download_url(url)


def test_validate_download_url_accepts_public_https() -> None:
    url = "https://example.com/files/sample.mp4"
    assert validate_download_url(url) == url


def test_format_bytes() -> None:
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_bytes(5 * 1024 * 1024) == "5.0 MB"


def _make_message(user_id: int, chat_id: int, text: str = "/files") -> Message:
    chat_type = "private" if chat_id > 0 else "group"
    return Message.model_validate(
        {
            "message_id": 1,
            "date": 0,
            "chat": {"id": chat_id, "type": chat_type, "title": "Test" if chat_id < 0 else None},
            "from": {"id": user_id, "is_bot": False, "first_name": "User"},
            "text": text,
        }
    )


@pytest.mark.asyncio
async def test_access_control_allows_group_members_and_blocks_strangers() -> None:
    mw = AccessControlMiddleware(
        allowed_user_ids=frozenset({111}),
        allowed_chat_ids=frozenset({-100999}),
        allow_public=False,
    )
    called: list[int] = []

    async def handler(event: Message, data: dict) -> str:
        called.append(event.from_user.id)  # type: ignore[union-attr]
        return "ok"

    # Friend (user 222) inside allowed group (-100999) is allowed
    assert await mw(handler, _make_message(222, -100999), {}) == "ok"
    # Friend (user 222) in DM is blocked unless added to ALLOWED_USER_IDS
    assert await mw(handler, _make_message(222, 222), {}) is None
    # Owner (user 111) in DM is allowed
    assert await mw(handler, _make_message(111, 111), {}) == "ok"
    assert called == [222, 111]


@pytest.mark.asyncio
async def test_access_control_public_mode() -> None:
    mw = AccessControlMiddleware(frozenset(), frozenset(), allow_public=True)

    async def handler(event: Message, data: dict) -> str:
        return "ok"

    assert await mw(handler, _make_message(777, 777), {}) == "ok"


def test_config_parses_wildcard_and_chat_ids(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("BOT_TOKEN=test:token\nALLOWED_USER_IDS=*\nALLOWED_CHAT_IDS=-1001, -1002\n")
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("ALLOWED_USER_IDS", raising=False)
    monkeypatch.delenv("ALLOWED_CHAT_IDS", raising=False)

    cfg = Config.from_env(env_file=env_file)
    assert cfg.allow_public is True
    assert cfg.allowed_user_ids == frozenset()
    assert cfg.allowed_chat_ids == frozenset({-1001, -1002})
