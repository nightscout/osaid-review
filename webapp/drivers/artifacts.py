"""Reading what a finished run left behind, safely.

Everything here treats the blob as hostile: a member is read by exact name, into memory, up to a
cap, and never extracted to disk. A name inside the archive is only ever compared with the name
asked for; it is never used as a path.

An artifact is either a zip (the usual case) or a raw file (an artifact uploaded un-zipped is the
file itself, and its artifact name is the file name). Reading member M of a raw artifact A returns
the file when M == A, and nothing otherwise.

`ArtifactTooLarge` (from `drivers.base`) means "there, but too big to read"; None means "not there".
"""

import io
import zipfile
import zlib
from collections.abc import Mapping
from pathlib import Path

from .base import ArtifactTooLarge

MiB = 1024 * 1024

# An artifact over this is not downloaded or opened at all.
MAX_ARTIFACT_BYTES = 200 * MiB
# One file inside it, uncompressed. A report embeds its screenshots, so it is by far the largest.
MAX_REPORT_BYTES = 25 * MiB
# Structured data (JSON) and prose (markdown, plain text): small, and they get parsed or shown.
MAX_JSON_BYTES = 1 * MiB
MAX_TEXT_BYTES = 1 * MiB
# A zip with more entries than this is refused: listing it alone costs time and memory.
MAX_MEMBERS = 20_000

_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06")
_READABLE_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
_CHUNK = 64 * 1024


def check_artifact_size(size: int, limit: int = MAX_ARTIFACT_BYTES) -> None:
    """Refuse an artifact by its declared size, before anything is downloaded."""
    if size > limit:
        raise ArtifactTooLarge(f"artifact is {size} bytes, over the {limit} byte limit")


def is_zip(blob: bytes) -> bool:
    return blob.startswith(_ZIP_SIGNATURES)


def read_capped(stream, max_bytes: int) -> bytes:
    """Read a stream to its end, in chunks, giving up as soon as it passes `max_bytes`.

    Raises ArtifactTooLarge without reading further. The check is on what actually comes out of
    the stream, so a zip header that understates its member's size does not get past it.
    """
    out = bytearray()
    while True:
        chunk = stream.read(min(_CHUNK, max_bytes + 1 - len(out)))
        if not chunk:
            return bytes(out)
        out += chunk
        if len(out) > max_bytes:
            raise ArtifactTooLarge(f"file is longer than {max_bytes} bytes")


def read_member(
    blob: bytes,
    artifact_name: str,
    member_name: str,
    max_bytes: int,
    *,
    max_artifact_bytes: int = MAX_ARTIFACT_BYTES,
) -> bytes | None:
    """One file of one downloaded artifact, by exact name.

    None: absent, ambiguous (the name appears twice), a directory entry, encrypted, an unusual
    compression method, or a corrupt archive. ArtifactTooLarge: the artifact is over
    `max_artifact_bytes`, the zip has too many entries, or the file is over `max_bytes`, whether
    its header says so or only its contents do.
    """
    check_artifact_size(len(blob), max_artifact_bytes)
    if not member_name:
        return None
    if not is_zip(blob):
        if member_name != artifact_name:
            return None
        if len(blob) > max_bytes:
            raise ArtifactTooLarge(f"file is {len(blob)} bytes, over {max_bytes}")
        return blob
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                raise ArtifactTooLarge(f"archive has {len(infos)} entries")
            matches = [info for info in infos if info.filename == member_name]
            if len(matches) != 1:
                return None
            info = matches[0]
            if info.is_dir() or info.flag_bits & 0x1 or info.compress_type not in _READABLE_METHODS:
                return None
            if info.file_size > max_bytes:
                raise ArtifactTooLarge(f"file declares {info.file_size} bytes, over {max_bytes}")
            with archive.open(info) as member:
                return read_capped(member, max_bytes)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
        return None


class InMemoryArtifactSource:
    """Artifacts held in a dict of name -> bytes (a zip, or a raw file)."""

    def __init__(
        self, artifacts: Mapping[str, bytes], *, max_artifact_bytes: int = MAX_ARTIFACT_BYTES
    ) -> None:
        self._artifacts = dict(artifacts)
        self._max_artifact_bytes = max_artifact_bytes

    def names(self) -> list[str]:
        return sorted(self._artifacts)

    def read(self, artifact_name: str, member_name: str, max_bytes: int) -> bytes | None:
        blob = self._artifacts.get(artifact_name)
        if blob is None:
            return None
        return read_member(
            blob, artifact_name, member_name, max_bytes, max_artifact_bytes=self._max_artifact_bytes
        )


class DirectoryArtifactSource:
    """Artifacts laid out on disk: each subdirectory of `root` is a zipped artifact (built in
    memory when asked for), each top-level file is a raw artifact. Symbolic links are ignored.

    For local mode and tests, which serve canned fixtures the way a real run's files would arrive.
    """

    def __init__(self, root: Path | str, *, max_artifact_bytes: int = MAX_ARTIFACT_BYTES) -> None:
        self._root = Path(root)
        self._max_artifact_bytes = max_artifact_bytes

    def _entries(self) -> dict[str, Path]:
        if not self._root.is_dir():
            return {}
        return {
            entry.name: entry
            for entry in sorted(self._root.iterdir())
            if not entry.name.startswith(".") and not entry.is_symlink()
        }

    def names(self) -> list[str]:
        return list(self._entries())

    def _files(self, directory: Path) -> list[Path]:
        return sorted(
            path for path in directory.rglob("*") if path.is_file() and not path.is_symlink()
        )

    def _blob(self, entry: Path) -> bytes:
        if entry.is_file():
            check_artifact_size(entry.stat().st_size, self._max_artifact_bytes)
            return entry.read_bytes()
        files = self._files(entry)
        check_artifact_size(sum(path.stat().st_size for path in files), self._max_artifact_bytes)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                info = zipfile.ZipInfo(path.relative_to(entry).as_posix(), (2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
        return buffer.getvalue()

    def read(self, artifact_name: str, member_name: str, max_bytes: int) -> bytes | None:
        entry = self._entries().get(artifact_name)
        if entry is None:
            return None
        return read_member(
            self._blob(entry),
            artifact_name,
            member_name,
            max_bytes,
            max_artifact_bytes=self._max_artifact_bytes,
        )
