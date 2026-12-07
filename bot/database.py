"""SQLite + FTS5 metadata index for files, documents, and download jobs."""

from __future__ import annotations

import asyncio
import mimetypes
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from bot.security import to_rel_posix


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class FileRecord:
    """Indexed file metadata stored in SQLite."""

    id: int
    rel_path: str
    name: str
    size_bytes: int
    mime_type: str
    tags: str
    telegram_file_id: Optional[str]
    updated_at: str


@dataclass(frozen=True)
class DownloadJobRecord:
    """Persisted background download job record."""

    id: int
    url: str
    target_rel_path: str
    status: str
    downloaded_bytes: int
    total_bytes: Optional[int]
    error: Optional[str]
    created_at: str
    updated_at: str


class Database:
    """Thread-safe async wrapper around SQLite with FTS5 full-text search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = asyncio.Lock()
        self._conn: sqlite3.Connection | None = None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    async def init(self) -> None:
        """Initialize SQLite tables, FTS5 virtual table, and sync triggers."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock:
            await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        self._conn = self._connect()
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                tags TEXT NOT NULL DEFAULT '',
                telegram_file_id TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                name,
                rel_path,
                tags,
                content='files',
                content_rowid='id'
            );

            CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
                INSERT INTO files_fts(rowid, name, rel_path, tags)
                VALUES (new.id, new.name, new.rel_path, new.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
                INSERT INTO files_fts(files_fts, rowid, name, rel_path, tags)
                VALUES ('delete', old.id, old.name, old.rel_path, old.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE ON files BEGIN
                INSERT INTO files_fts(files_fts, rowid, name, rel_path, tags)
                VALUES ('delete', old.id, old.name, old.rel_path, old.tags);
                INSERT INTO files_fts(rowid, name, rel_path, tags)
                VALUES (new.id, new.name, new.rel_path, new.tags);
            END;

            CREATE TABLE IF NOT EXISTS download_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                target_rel_path TEXT NOT NULL,
                status TEXT NOT NULL,
                downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                total_bytes INTEGER,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        async with self._lock:
            if self._conn is not None:
                await asyncio.to_thread(self._conn.close)
                self._conn = None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not initialized. Call await db.init() first.")
        return self._conn

    @staticmethod
    def _row_to_file(row: sqlite3.Row) -> FileRecord:
        return FileRecord(
            id=row["id"],
            rel_path=row["rel_path"],
            name=row["name"],
            size_bytes=row["size_bytes"],
            mime_type=row["mime_type"],
            tags=row["tags"],
            telegram_file_id=row["telegram_file_id"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> DownloadJobRecord:
        return DownloadJobRecord(
            id=row["id"],
            url=row["url"],
            target_rel_path=row["target_rel_path"],
            status=row["status"],
            downloaded_bytes=row["downloaded_bytes"],
            total_bytes=row["total_bytes"],
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def upsert_file(
        self,
        rel_path: str,
        size_bytes: int,
        mime_type: str | None = None,
        tags: str | None = None,
        telegram_file_id: str | None = None,
    ) -> FileRecord:
        """Insert or update a file record by relative path."""
        name = Path(rel_path).name
        guessed_mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        now = _utc_now()

        def _op() -> FileRecord:
            conn = self._require_conn()
            existing = conn.execute(
                "SELECT id, tags, telegram_file_id FROM files WHERE rel_path = ?",
                (rel_path,),
            ).fetchone()

            final_tags = tags if tags is not None else (existing["tags"] if existing else "")
            final_file_id = (
                telegram_file_id
                if telegram_file_id is not None
                else (existing["telegram_file_id"] if existing else None)
            )

            conn.execute(
                """
                INSERT INTO files (rel_path, name, size_bytes, mime_type, tags, telegram_file_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    name = excluded.name,
                    size_bytes = excluded.size_bytes,
                    mime_type = excluded.mime_type,
                    tags = ?,
                    telegram_file_id = ?,
                    updated_at = excluded.updated_at
                """,
                (
                    rel_path,
                    name,
                    size_bytes,
                    guessed_mime,
                    final_tags,
                    final_file_id,
                    now,
                    final_tags,
                    final_file_id,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM files WHERE rel_path = ?", (rel_path,)).fetchone()
            assert row is not None
            return self._row_to_file(row)

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def get_file_by_id(self, file_id: int) -> FileRecord | None:
        """Fetch a single file record by numeric ID."""
        def _op() -> FileRecord | None:
            row = self._require_conn().execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            return self._row_to_file(row) if row else None

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def get_file_by_path(self, rel_path: str) -> FileRecord | None:
        """Fetch a single file record by relative path."""
        def _op() -> FileRecord | None:
            row = self._require_conn().execute(
                "SELECT * FROM files WHERE rel_path = ?", (rel_path,)
            ).fetchone()
            return self._row_to_file(row) if row else None

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def delete_file_by_path(self, rel_path: str) -> bool:
        """Remove a file record (or directory prefix) from the index."""
        def _op() -> bool:
            conn = self._require_conn()
            cur = conn.execute(
                "DELETE FROM files WHERE rel_path = ? OR rel_path LIKE ?",
                (rel_path, f"{rel_path}/%"),
            )
            conn.commit()
            return cur.rowcount > 0

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def set_tags(self, file_id: int, tags: str) -> FileRecord | None:
        """Update tags for a file record."""
        now = _utc_now()

        def _op() -> FileRecord | None:
            conn = self._require_conn()
            conn.execute(
                "UPDATE files SET tags = ?, updated_at = ? WHERE id = ?",
                (tags.strip(), now, file_id),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            return self._row_to_file(row) if row else None

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def update_telegram_file_id(self, rel_path: str, file_id: str) -> None:
        """Cache Telegram's file_id for fast zero-upload re-delivery."""
        now = _utc_now()

        def _op() -> None:
            conn = self._require_conn()
            conn.execute(
                "UPDATE files SET telegram_file_id = ?, updated_at = ? WHERE rel_path = ?",
                (file_id, now, rel_path),
            )
            conn.commit()

        async with self._lock:
            await asyncio.to_thread(_op)

    async def search_files(self, query: str, limit: int = 20) -> list[FileRecord]:
        """Search files by FTS5 prefix terms, falling back to LIKE for symbols."""
        tokens = [t.strip() for t in query.split() if t.strip()]
        if not tokens:
            return await self.list_recent_files(limit=limit)

        # Escape double quotes in FTS5 phrase queries and append * for prefix matching.
        fts_expr = " ".join('"' + t.replace('"', '""') + '"*' for t in tokens)
        like_pattern = f"%{query.strip()}%"

        def _op() -> list[FileRecord]:
            conn = self._require_conn()
            try:
                rows = conn.execute(
                    """
                    SELECT f.* FROM files f
                    JOIN files_fts fts ON f.id = fts.rowid
                    WHERE files_fts MATCH ?
                    ORDER BY rank, f.updated_at DESC
                    LIMIT ?
                    """,
                    (fts_expr, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []

            if not rows:
                rows = conn.execute(
                    """
                    SELECT * FROM files
                    WHERE name LIKE ? OR rel_path LIKE ? OR tags LIKE ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (like_pattern, like_pattern, like_pattern, limit),
                ).fetchall()

            return [self._row_to_file(r) for r in rows]

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def list_recent_files(self, limit: int = 20, prefix: str | None = None) -> list[FileRecord]:
        """List recently indexed files, optionally scoped under a folder prefix."""
        def _op() -> list[FileRecord]:
            conn = self._require_conn()
            if prefix:
                rows = conn.execute(
                    """
                    SELECT * FROM files
                    WHERE rel_path LIKE ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (f"{prefix.rstrip('/')}/%", limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM files ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_file(r) for r in rows]

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def sync_from_disk(self, storage_root: Path) -> tuple[int, int]:
        """Scan `storage_root` on disk and reconcile SQLite index. Returns (indexed, removed)."""
        disk_files: list[tuple[str, int, str]] = []
        root = storage_root.resolve()
        for path in root.rglob("*"):
            if path.is_file() and not path.name.endswith(".part"):
                rel = to_rel_posix(root, path)
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                disk_files.append((rel, path.stat().st_size, mime))

        def _op() -> tuple[int, int]:
            conn = self._require_conn()
            now = _utc_now()
            seen = {rel for rel, _, _ in disk_files}
            existing_rows = conn.execute("SELECT rel_path FROM files").fetchall()
            existing_paths = {r["rel_path"] for r in existing_rows}

            removed = 0
            for stale in existing_paths - seen:
                conn.execute("DELETE FROM files WHERE rel_path = ?", (stale,))
                removed += 1

            for rel, size_bytes, mime in disk_files:
                name = Path(rel).name
                conn.execute(
                    """
                    INSERT INTO files (rel_path, name, size_bytes, mime_type, tags, updated_at)
                    VALUES (?, ?, ?, ?, '', ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        name = excluded.name,
                        size_bytes = excluded.size_bytes,
                        mime_type = excluded.mime_type,
                        updated_at = excluded.updated_at
                    """,
                    (rel, name, size_bytes, mime, now),
                )

            conn.commit()
            return len(disk_files), removed

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def create_download_job(self, url: str, target_rel_path: str) -> DownloadJobRecord:
        """Insert a new queued download job."""
        now = _utc_now()

        def _op() -> DownloadJobRecord:
            conn = self._require_conn()
            cur = conn.execute(
                """
                INSERT INTO download_jobs (url, target_rel_path, status, downloaded_bytes, created_at, updated_at)
                VALUES (?, ?, 'queued', 0, ?, ?)
                """,
                (url, target_rel_path, now, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM download_jobs WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            assert row is not None
            return self._row_to_job(row)

        async with self._lock:
            return await asyncio.to_thread(_op)

    async def update_download_job(
        self,
        job_id: int,
        *,
        status: str | None = None,
        downloaded_bytes: int | None = None,
        total_bytes: int | None = None,
        target_rel_path: str | None = None,
        error: str | None = None,
    ) -> None:
        """Update status and progress counters for a download job."""
        now = _utc_now()

        def _op() -> None:
            conn = self._require_conn()
            fields: list[str] = ["updated_at = ?"]
            params: list[object] = [now]

            if status is not None:
                fields.append("status = ?")
                params.append(status)
            if downloaded_bytes is not None:
                fields.append("downloaded_bytes = ?")
                params.append(downloaded_bytes)
            if total_bytes is not None:
                fields.append("total_bytes = ?")
                params.append(total_bytes)
            if target_rel_path is not None:
                fields.append("target_rel_path = ?")
                params.append(target_rel_path)
            if error is not None:
                fields.append("error = ?")
                params.append(error)

            params.append(job_id)
            conn.execute(
                f"UPDATE download_jobs SET {', '.join(fields)} WHERE id = ?",
                params,
            )
            conn.commit()

        async with self._lock:
            await asyncio.to_thread(_op)

    async def list_download_jobs(self, limit: int = 15) -> list[DownloadJobRecord]:
        """Return most recent download jobs."""
        def _op() -> list[DownloadJobRecord]:
            rows = (
                self._require_conn()
                .execute("SELECT * FROM download_jobs ORDER BY id DESC LIMIT ?", (limit,))
                .fetchall()
            )
            return [self._row_to_job(r) for r in rows]

        async with self._lock:
            return await asyncio.to_thread(_op)
