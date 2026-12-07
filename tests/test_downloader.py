"""Tests for DownloadManager streaming worker and filename helpers."""

import asyncio
from pathlib import Path

from aiohttp import web
import pytest

import bot.downloader as downloader_mod
from bot.database import Database
from bot.downloader import DownloadManager, DownloadProgress, extract_filename_from_headers, unique_destination


def test_extract_filename_from_headers() -> None:
    assert (
        extract_filename_from_headers(
            "https://example.com/dl?id=1",
            'attachment; filename="My Movie (2025).mp4"',
            fallback="dl",
        )
        == "My Movie (2025).mp4"
    )
    assert (
        extract_filename_from_headers(
            "https://example.com/media/lecture_01.pdf",
            None,
            fallback="dl",
        )
        == "lecture_01.pdf"
    )


def test_unique_destination_avoids_overwrite(tmp_path: Path) -> None:
    (tmp_path / "clip.mp4").write_bytes(b"first")
    second = unique_destination(tmp_path, "clip.mp4")
    assert second.name == "clip (1).mp4"


@pytest.mark.asyncio
async def test_download_manager_streams_and_indexes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"hello-streaming-video-bytes" * 500

    async def handle_file(request: web.Request) -> web.Response:
        return web.Response(
            body=payload,
            headers={
                "Content-Type": "video/mp4",
                "Content-Disposition": 'attachment; filename="sample_clip.mp4"',
            },
        )

    app = web.Application()
    app.router.add_get("/video", handle_file)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    # Bypass localhost SSRF guard only for this local mock test server.
    monkeypatch.setattr(downloader_mod, "validate_download_url", lambda u: u)

    storage = tmp_path / "storage"
    db = Database(tmp_path / "bot.db")
    await db.init()
    manager = DownloadManager(storage_root=storage, db=db, max_concurrent=1)
    await manager.start()

    done_event = asyncio.Event()
    events: list[DownloadProgress] = []

    async def on_update(progress: DownloadProgress) -> None:
        events.append(progress)
        if progress.status in {"completed", "failed", "cancelled"}:
            done_event.set()

    try:
        job_id = await manager.enqueue(
            url=f"http://127.0.0.1:{port}/video",
            target_dir="movies",
            on_update=on_update,
        )
        await asyncio.wait_for(done_event.wait(), timeout=5.0)

        assert any(e.status == "completed" and e.job_id == job_id for e in events)
        saved = storage / "movies" / "sample_clip.mp4"
        assert saved.exists()
        assert saved.read_bytes() == payload

        rec = await db.get_file_by_path("movies/sample_clip.mp4")
        assert rec is not None
        assert rec.size_bytes == len(payload)
    finally:
        await manager.stop()
        await db.close()
        await runner.cleanup()
