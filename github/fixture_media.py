"""Serves the invented images and videos of the fixture pull request from local files.

fixtures/github_pulls.toml lists, for each file in fixtures/media/, the URLs the invented HTML
refers to it by. A URL matches on its host and path only: the query string (GitHub puts a
short-lived token there) is ignored, and so is any credential. A `Range` header is honoured the
way GitHub's media servers honour it, so a browser can seek in a video.
"""

import re
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .gateway import MEDIA_TYPES, Media, NotFound, media_url_allowed

CHUNK = 64 * 1024
_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".mp4": "video/mp4"}
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def _key(url: str) -> str:
    parts = urlsplit(url)
    return f"{(parts.hostname or '').lower()}{parts.path}"


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """The first and last byte a `Range` header asks for, or None when it asks for the whole
    file or says something this does not understand (a server may ignore such a header).
    Raises ValueError when the range lies outside the file."""
    match = _RANGE.fullmatch((header or "").strip())
    if not match or match.group(1) == match.group(2) == "":
        return None
    first, last = match.groups()
    if first == "":  # the final n bytes
        count = int(last)
        if count == 0:
            raise ValueError("empty range")
        return max(size - count, 0), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("range outside the file")
    return start, end


def _chunks(path: Path, start: int, end: int) -> Generator[bytes]:
    with path.open("rb") as handle:
        handle.seek(start)
        left = end - start + 1
        while left > 0:
            data = handle.read(min(CHUNK, left))
            if not data:
                return
            left -= len(data)
            yield data


class FixtureMedia:
    def __init__(self, directory: Path, entries: list[dict[str, Any]]) -> None:
        self._files: dict[str, Path] = {}
        for entry in entries:
            for url in entry["urls"]:
                self._files[_key(url)] = Path(directory) / entry["file"]

    def open(self, url: str, byte_range: str | None = None) -> Media:
        if not media_url_allowed(url):
            raise NotFound(url)
        path = self._files.get(_key(url))
        content_type = _TYPES.get(path.suffix.lower()) if path else None
        if path is None or content_type not in MEDIA_TYPES or not path.is_file():
            raise NotFound(url)
        size = path.stat().st_size
        try:
            wanted = parse_range(byte_range, size)
        except ValueError:
            raise NotFound(url) from None
        if wanted is None:
            chunks = _chunks(path, 0, size - 1)
            return Media(200, content_type, chunks, size, close=chunks.close)
        start, end = wanted
        chunks = _chunks(path, start, end)
        return Media(
            206,
            content_type,
            chunks,
            end - start + 1,
            content_range=f"bytes {start}-{end}/{size}",
            close=chunks.close,
        )
