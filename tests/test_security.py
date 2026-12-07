"""Tests for path sandboxing, filename sanitization, and URL validation."""

from pathlib import Path
import pytest

from bot.security import (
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
