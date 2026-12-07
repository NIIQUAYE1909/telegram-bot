"""Async background media/file download worker queue using aiohttp."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Optional
from urllib.parse import unquote, urlparse

import aiohttp

from bot.database import Database
from bot.security import (
    resolve_safe_path,
    sanitize_filename,
    to_rel_posix,
    validate_download_url,
)

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 64 * 1024  # 64 KB
_PROGRESS_INTERVAL_SECONDS = 2.5
_CONTENT_DISP_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', re.IGNORECASE)

ProgressCallback = Callable[["DownloadProgress"], Awaitable[None]]


@dataclass(frozen=True)
class DownloadProgress:
    """Snapshot passed to progress/completion callbacks."""

    job_id: int
    status: str
    rel_path: str
    downloaded_bytes: int
    total_bytes: Optional[int]
    speed_bps: float
    error: Optional[str] = None


@dataclass
class _QueuedRequest:
    job_id: int
    url: str
    target_dir: str
    requested_filename: Optional[str]
    on_update: Optional[ProgressCallback]


def extract_filename_from_headers(
    url: str,
    content_disposition: str | None,
    fallback: str,
) -> str:
    """Determine a safe filename from Content-Disposition or URL path."""
    if content_disposition:
        match = _CONTENT_DISP_RE.search(content_disposition)
        if match:
            raw_name = unquote(match.group(1).strip())
            return sanitize_filename(raw_name, fallback=fallback)

    parsed_name = unquote(Path(urlparse(url).path).name)
    if parsed_name:
        return sanitize_filename(parsed_name, fallback=fallback)

    return sanitize_filename(fallback, fallback="download")


def unique_destination(directory: Path, filename: str) -> Path:
    """Avoid overwriting existing files by appending ` (n)` when needed."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        numbered = directory / f"{stem} ({counter}){suffix}"
        if not numbered.exists():
            return numbered
        counter += 1


class DownloadManager:
    """Background asyncio queue for streaming HTTP(S) downloads to STORAGE_ROOT."""

    def __init__(
        self,
        storage_root: Path,
        db: Database,
        max_concurrent: int = 2,
    ) -> None:
        self.storage_root = storage_root.resolve()
        self.db = db
        self.max_concurrent = max(1, max_concurrent)
        self._queue: asyncio.Queue[_QueuedRequest] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []
        self._active_tasks: dict[int, asyncio.Task[None]] = {}
        self._cancelled_jobs: set[int] = set()
        self._session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        """Start background worker tasks and shared HTTP client session."""
        if self._workers:
            return
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120)
        self._session = aiohttp.ClientSession(timeout=timeout)
        self._workers = [
            asyncio.create_task(self._worker_loop(i), name=f"dl-worker-{i}")
            for i in range(self.max_concurrent)
        ]

    async def stop(self) -> None:
        """Gracefully cancel workers and close HTTP session."""
        for task in self._active_tasks.values():
            task.cancel()
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._active_tasks.clear()
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def enqueue(
        self,
        url: str,
        target_dir: str = "movies",
        filename: str | None = None,
        on_update: ProgressCallback | None = None,
    ) -> int:
        """Validate URL/path, persist job row, and push to the download queue."""
        safe_url = validate_download_url(url)
        dest_dir = resolve_safe_path(self.storage_root, target_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        initial_name = (
            sanitize_filename(filename)
            if filename
            else extract_filename_from_headers(safe_url, None, "download")
        )
        initial_rel = to_rel_posix(self.storage_root, dest_dir / initial_name)
        job = await self.db.create_download_job(safe_url, initial_rel)

        await self._queue.put(
            _QueuedRequest(
                job_id=job.id,
                url=safe_url,
                target_dir=target_dir,
                requested_filename=filename,
                on_update=on_update,
            )
        )
        return job.id

    async def cancel_job(self, job_id: int) -> bool:
        """Cancel a queued or running download job."""
        self._cancelled_jobs.add(job_id)
        task = self._active_tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            return True
        await self.db.update_download_job(job_id, status="cancelled")
        return True

    async def _worker_loop(self, worker_idx: int) -> None:
        while True:
            req = await self._queue.get()
            try:
                if req.job_id in self._cancelled_jobs:
                    await self.db.update_download_job(req.job_id, status="cancelled")
                    await self._notify(
                        req.on_update,
                        DownloadProgress(
                            job_id=req.job_id,
                            status="cancelled",
                            rel_path="",
                            downloaded_bytes=0,
                            total_bytes=None,
                            speed_bps=0.0,
                        ),
                    )
                    continue

                task = asyncio.create_task(self._run_download(req))
                self._active_tasks[req.job_id] = task
                try:
                    await task
                finally:
                    self._active_tasks.pop(req.job_id, None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Worker %d unexpected failure on job %d: %s", worker_idx, req.job_id, exc)
            finally:
                self._queue.task_done()

    async def _run_download(self, req: _QueuedRequest) -> None:
        assert self._session is not None
        dest_dir = resolve_safe_path(self.storage_root, req.target_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        part_path: Path | None = None
        rel_path = ""

        try:
            async with self._session.get(req.url, allow_redirects=True) as resp:
                resp.raise_for_status()
                validate_download_url(str(resp.url))

                chosen_name = (
                    sanitize_filename(req.requested_filename)
                    if req.requested_filename
                    else extract_filename_from_headers(
                        str(resp.url),
                        resp.headers.get("Content-Disposition"),
                        fallback=f"download_{req.job_id}",
                    )
                )
                final_path = unique_destination(dest_dir, chosen_name)
                part_path = final_path.with_name(f"{final_path.name}.part")
                rel_path = to_rel_posix(self.storage_root, final_path)

                total_bytes = resp.content_length
                await self.db.update_download_job(
                    req.job_id,
                    status="downloading",
                    total_bytes=total_bytes,
                    target_rel_path=rel_path,
                )

                downloaded = 0
                start_ts = time.monotonic()
                last_emit_ts = start_ts

                with part_path.open("wb") as fp:
                    async for chunk in resp.content.iter_chunked(_CHUNK_SIZE):
                        fp.write(chunk)
                        downloaded += len(chunk)

                        now = time.monotonic()
                        if now - last_emit_ts >= _PROGRESS_INTERVAL_SECONDS:
                            elapsed = max(0.001, now - start_ts)
                            speed = downloaded / elapsed
                            await self.db.update_download_job(
                                req.job_id, downloaded_bytes=downloaded
                            )
                            await self._notify(
                                req.on_update,
                                DownloadProgress(
                                    job_id=req.job_id,
                                    status="downloading",
                                    rel_path=rel_path,
                                    downloaded_bytes=downloaded,
                                    total_bytes=total_bytes,
                                    speed_bps=speed,
                                ),
                            )
                            last_emit_ts = now

            part_path.replace(final_path)
            mime_type = resp.headers.get("Content-Type", "").split(";")[0].strip() or None
            await self.db.upsert_file(
                rel_path=rel_path,
                size_bytes=downloaded,
                mime_type=mime_type,
            )
            await self.db.update_download_job(
                req.job_id,
                status="completed",
                downloaded_bytes=downloaded,
                total_bytes=total_bytes or downloaded,
            )
            elapsed = max(0.001, time.monotonic() - start_ts)
            await self._notify(
                req.on_update,
                DownloadProgress(
                    job_id=req.job_id,
                    status="completed",
                    rel_path=rel_path,
                    downloaded_bytes=downloaded,
                    total_bytes=total_bytes or downloaded,
                    speed_bps=downloaded / elapsed,
                ),
            )

        except asyncio.CancelledError:
            if part_path and part_path.exists():
                part_path.unlink(missing_ok=True)
            await self.db.update_download_job(req.job_id, status="cancelled")
            await self._notify(
                req.on_update,
                DownloadProgress(
                    job_id=req.job_id,
                    status="cancelled",
                    rel_path=rel_path,
                    downloaded_bytes=0,
                    total_bytes=None,
                    speed_bps=0.0,
                ),
            )
        except Exception as exc:
            if part_path and part_path.exists():
                part_path.unlink(missing_ok=True)
            err_msg = str(exc)[:400]
            await self.db.update_download_job(req.job_id, status="failed", error=err_msg)
            await self._notify(
                req.on_update,
                DownloadProgress(
                    job_id=req.job_id,
                    status="failed",
                    rel_path=rel_path,
                    downloaded_bytes=0,
                    total_bytes=None,
                    speed_bps=0.0,
                    error=err_msg,
                ),
            )

    @staticmethod
    async def _notify(cb: ProgressCallback | None, progress: DownloadProgress) -> None:
        if cb is None:
            return
        try:
            await cb(progress)
        except Exception:
            logger.debug("Progress callback failed", exc_info=True)
