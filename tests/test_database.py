"""Tests for SQLite + FTS5 metadata index and disk sync."""

from pathlib import Path
import pytest

from bot.database import Database


@pytest.mark.asyncio
async def test_file_indexing_fts_search_and_tags(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        rec = await db.upsert_file(
            rel_path="documents/computer_architecture_notes.pdf",
            size_bytes=2048,
            mime_type="application/pdf",
        )
        assert rec.id > 0
        await db.set_tags(rec.id, "risc-v pipeline semester5")
        await db.update_telegram_file_id(rec.rel_path, "FILE_ID_ABC")

        by_name = await db.search_files("architecture")
        assert len(by_name) == 1
        assert by_name[0].telegram_file_id == "FILE_ID_ABC"

        by_tag = await db.search_files("risc")
        assert len(by_tag) == 1
        assert by_tag[0].id == rec.id
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_sync_from_disk_adds_and_prunes(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    (storage / "documents").mkdir(parents=True)
    f1 = storage / "documents" / "syllabus.pdf"
    f1.write_bytes(b"pdf-bytes")
    part_file = storage / "documents" / "unfinished.mp4.part"
    part_file.write_bytes(b"partial")

    db = Database(tmp_path / "test.db")
    await db.init()
    try:
        indexed, removed = await db.sync_from_disk(storage)
        assert indexed == 1
        assert removed == 0

        f1.unlink()
        indexed2, removed2 = await db.sync_from_disk(storage)
        assert indexed2 == 0
        assert removed2 == 1
    finally:
        await db.close()
