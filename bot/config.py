"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

PUBLIC_BOT_UPLOAD_LIMIT_BYTES = 50 * 1024 * 1024  # 50 MB
LOCAL_BOT_UPLOAD_LIMIT_BYTES = 2000 * 1024 * 1024  # 2,000 MB
PUBLIC_BOT_DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024  # 20 MB


def _parse_int_ids(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned and cleaned != "*":
            ids.add(int(cleaned))
    return frozenset(ids)


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration for the Telegram bot."""

    bot_token: str
    allowed_user_ids: frozenset[int]
    allowed_chat_ids: frozenset[int]
    allow_public: bool
    storage_root: Path
    db_path: Path
    local_bot_api_url: str | None
    max_concurrent_downloads: int

    @property
    def max_upload_bytes(self) -> int:
        """Maximum file size the bot can send through Telegram."""
        if self.local_bot_api_url:
            return LOCAL_BOT_UPLOAD_LIMIT_BYTES
        return PUBLIC_BOT_UPLOAD_LIMIT_BYTES

    @property
    def max_bot_download_bytes(self) -> int | None:
        """Maximum file size the bot can download from Telegram (None = unlimited)."""
        if self.local_bot_api_url:
            return None
        return PUBLIC_BOT_DOWNLOAD_LIMIT_BYTES

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "Config":
        """Load configuration from `.env` and process environment."""
        if env_file is not None:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        token = os.getenv("BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("BOT_TOKEN environment variable is required.")

        raw_users = os.getenv("ALLOWED_USER_IDS", "").strip()
        allow_public = raw_users == "*"
        allowed_ids = _parse_int_ids(raw_users)
        allowed_chats = _parse_int_ids(os.getenv("ALLOWED_CHAT_IDS", ""))
        storage_root = Path(os.getenv("STORAGE_ROOT", "./storage")).resolve()
        db_path = Path(os.getenv("DB_PATH", "./data/bot.db")).resolve()
        local_api = os.getenv("LOCAL_BOT_API_URL", "").strip() or None
        max_downloads = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2")))

        return cls(
            bot_token=token,
            allowed_user_ids=allowed_ids,
            allowed_chat_ids=allowed_chats,
            allow_public=allow_public,
            storage_root=storage_root,
            db_path=db_path,
            local_bot_api_url=local_api,
            max_concurrent_downloads=max_downloads,
        )

    def ensure_directories(self) -> None:
        """Create required storage and database parent directories."""
        self.storage_root.mkdir(parents=True, exist_ok=True)
        for sub in ("documents", "movies", "downloads"):
            (self.storage_root / sub).mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
