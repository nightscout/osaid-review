"""Reading a downloaded artifact: by exact name, in memory, under a cap."""

import io
import struct
import zipfile

import pytest

from drivers import artifacts
from drivers.artifacts import (
    MAX_ARTIFACT_BYTES,
    DirectoryArtifactSource,
    InMemoryArtifactSource,
    read_capped,
    read_member,
)
from drivers.base import ArtifactTooLarge

MiB = 1024 * 1024


def make_zip(files: dict[str, bytes | str], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_the_limits_are_the_documented_ones():
    assert 200 * MiB == MAX_ARTIFACT_BYTES
    assert 25 * MiB == artifacts.MAX_REPORT_BYTES
    assert artifacts.MAX_JSON_BYTES == artifacts.MAX_TEXT_BYTES == MiB


class TestRawAndZip:
    def test_a_raw_artifact_is_the_file_itself(self):
        assert read_member(b"<p>hi</p>", "report.html", "report.html", 100) == b"<p>hi</p>"

    def test_a_raw_artifact_has_no_other_members(self):
        assert read_member(b"<p>hi</p>", "report.html", "other.html", 100) is None
        assert read_member(b"<p>hi</p>", "report.html", "", 100) is None

    def test_a_zip_member_is_read_by_name(self):
        blob = make_zip({"a.txt": "one", "b.txt": "two"})
        assert read_member(blob, "bundle", "b.txt", 100) == b"two"

    def test_a_zip_is_not_a_raw_file_of_its_own_name(self):
        blob = make_zip({"a.txt": "one"})
        assert read_member(blob, "bundle", "bundle", 100) is None

    def test_only_the_exact_name_matches(self):
        blob = make_zip({"sub/report.html": "x", "Report.html": "y", "report.html.bak": "z"})
        for name in ("report.html", "report", "sub", "sub/", "./sub/report.html", "REPORT.HTML"):
            assert read_member(blob, "bundle", name, 100) is None
        assert read_member(blob, "bundle", "sub/report.html", 100) == b"x"

    def test_directory_entries_are_not_files(self):
        blob = make_zip({"sub/": "", "sub/a.txt": "x"})
        assert read_member(blob, "bundle", "sub/", 100) is None

    def test_a_name_that_appears_twice_is_ambiguous(self):
        with pytest.warns(UserWarning, match="Duplicate name"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("a.txt", "first")
                archive.writestr("a.txt", "second")
            blob = buffer.getvalue()
        assert read_member(blob, "bundle", "a.txt", 100) is None

    def test_an_unusual_compression_method_is_not_read(self):
        blob = make_zip({"a.txt": "one" * 100}, method=zipfile.ZIP_BZIP2)
        assert read_member(blob, "bundle", "a.txt", 1000) is None

    def test_an_encrypted_member_is_not_read(self):
        blob = bytearray(make_zip({"a.txt": "one"}))
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            blob[blob.index(signature) + offset] |= 0x1
        assert read_member(bytes(blob), "bundle", "a.txt", 100) is None

    def test_a_corrupt_zip_is_not_read(self):
        assert read_member(b"PK\x03\x04 not really a zip", "bundle", "a.txt", 100) is None
        blob = bytearray(make_zip({"a.txt": "hello " * 50}))
        blob[blob.index(b"PK\x03\x04") + 40] ^= 0xFF  # damage the compressed data
        assert read_member(bytes(blob), "bundle", "a.txt", 1000) is None

    def test_nothing_is_extracted_to_disk(self, monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("extracted")

        monkeypatch.setattr(zipfile.ZipFile, "extract", refuse)
        monkeypatch.setattr(zipfile.ZipFile, "extractall", refuse)
        blob = make_zip({"../escape.txt": "x", "a.txt": "y"})
        assert read_member(blob, "bundle", "a.txt", 100) == b"y"
        assert read_member(blob, "bundle", "../escape.txt", 100) == b"x"  # a name, never a path

    def test_too_many_entries_are_refused(self, monkeypatch):
        monkeypatch.setattr(artifacts, "MAX_MEMBERS", 2)
        blob = make_zip({"a": "1", "b": "2", "c": "3"})
        with pytest.raises(ArtifactTooLarge):
            read_member(blob, "bundle", "a", 100)


class TestCaps:
    def test_a_raw_file_over_the_cap_is_too_large_not_absent(self):
        with pytest.raises(ArtifactTooLarge):
            read_member(b"x" * 11, "f", "f", 10)
        assert read_member(b"x" * 10, "f", "f", 10) == b"x" * 10

    def test_a_member_whose_header_declares_too_much_is_refused_unread(self, monkeypatch):
        blob = make_zip({"big.txt": b"\0" * (30 * MiB)})
        assert len(blob) < 100_000  # it compresses to nothing: a zip bomb in miniature

        def refuse(*args, **kwargs):
            raise AssertionError("decompressed")

        monkeypatch.setattr(artifacts, "read_capped", refuse)
        with pytest.raises(ArtifactTooLarge):
            read_member(blob, "bundle", "big.txt", 25 * MiB)

    def test_a_member_at_the_cap_is_read(self):
        blob = make_zip({"a.txt": b"\0" * 1000})
        assert read_member(blob, "bundle", "a.txt", 1000) == b"\0" * 1000
        with pytest.raises(ArtifactTooLarge):
            read_member(blob, "bundle", "a.txt", 999)

    def test_reading_stops_as_soon_as_the_stream_passes_the_cap(self):
        class Endless:
            read_so_far = 0

            def read(self, size=-1):
                assert size > 0, "an unbounded read"
                self.read_so_far += size
                return b"x" * size

        stream = Endless()
        with pytest.raises(ArtifactTooLarge):
            read_capped(stream, 200_000)
        assert stream.read_so_far == 200_001

    def test_a_header_that_understates_the_size_does_not_get_past_the_cap(self):
        payload = b"\0" * 300_000
        blob = bytearray(make_zip({"a.txt": payload}))
        lie = struct.pack("<I", 100)
        local = blob.index(b"PK\x03\x04")
        central = blob.index(b"PK\x01\x02")
        blob[local + 22 : local + 26] = lie  # uncompressed size, local header
        blob[central + 24 : central + 28] = lie  # and central directory
        try:
            data = read_member(bytes(blob), "bundle", "a.txt", 1000)
        except ArtifactTooLarge:
            return
        assert data is None or len(data) <= 1000
        assert data != payload

    def test_an_artifact_over_the_limit_is_too_large_without_being_read(self):
        with pytest.raises(ArtifactTooLarge):
            artifacts.check_artifact_size(MAX_ARTIFACT_BYTES + 1)
        artifacts.check_artifact_size(MAX_ARTIFACT_BYTES)

        blob = make_zip({"a.txt": "x"})
        with pytest.raises(ArtifactTooLarge):
            read_member(blob, "bundle", "a.txt", 100, max_artifact_bytes=len(blob) - 1)


class TestInMemorySource:
    def test_names_and_reads(self):
        source = InMemoryArtifactSource({"z.html": b"<p>", "bundle": make_zip({"a.txt": "one"})})
        assert source.names() == ["bundle", "z.html"]
        assert source.read("bundle", "a.txt", 100) == b"one"
        assert source.read("z.html", "z.html", 100) == b"<p>"

    def test_an_absent_artifact_or_member_is_none(self):
        source = InMemoryArtifactSource({"bundle": make_zip({"a.txt": "one"})})
        assert source.read("nope", "a.txt", 100) is None
        assert source.read("bundle", "nope.txt", 100) is None

    def test_an_artifact_over_its_limit_is_too_large_and_absent_is_still_none(self):
        source = InMemoryArtifactSource({"raw": b"x" * 200}, max_artifact_bytes=100)
        with pytest.raises(ArtifactTooLarge):
            source.read("raw", "raw", 1000)
        assert source.read("other", "raw", 1000) is None


class TestDirectorySource:
    @pytest.fixture
    def root(self, tmp_path):
        (tmp_path / "run-1" / "sub").mkdir(parents=True)
        (tmp_path / "run-1" / "run.json").write_text("{}")
        (tmp_path / "run-1" / "sub" / "deep.txt").write_text("deep")
        (tmp_path / "report.html").write_text("<p>raw</p>")
        (tmp_path / ".hidden").write_text("no")
        (tmp_path / "link").symlink_to(tmp_path / "report.html")
        return tmp_path

    def test_directories_are_zips_and_files_are_raw(self, root):
        source = DirectoryArtifactSource(root)
        assert source.names() == ["report.html", "run-1"]
        assert source.read("run-1", "run.json", 100) == b"{}"
        assert source.read("run-1", "sub/deep.txt", 100) == b"deep"
        assert source.read("report.html", "report.html", 100) == b"<p>raw</p>"

    def test_what_is_not_there_is_none(self, root):
        source = DirectoryArtifactSource(root)
        assert source.read("run-1", "report.html", 100) is None
        assert source.read("../etc", "passwd", 100) is None
        assert source.read("link", "link", 100) is None
        assert source.read(".hidden", ".hidden", 100) is None
        assert DirectoryArtifactSource(root / "nowhere").names() == []

    def test_the_zip_it_builds_is_a_zip(self, root):
        blob = DirectoryArtifactSource(root)._blob(root / "run-1")
        assert sorted(zipfile.ZipFile(io.BytesIO(blob)).namelist()) == ["run.json", "sub/deep.txt"]

    def test_an_artifact_over_the_limit_is_refused_before_it_is_read(self, root, monkeypatch):
        (root / "run-1" / "big.bin").write_bytes(b"\0" * 5000)

        def refuse(self):
            raise AssertionError("read")

        monkeypatch.setattr(type(root), "read_bytes", refuse)
        source = DirectoryArtifactSource(root, max_artifact_bytes=1000)
        with pytest.raises(ArtifactTooLarge):
            source.read("run-1", "run.json", 100)
        with pytest.raises(ArtifactTooLarge):
            DirectoryArtifactSource(root, max_artifact_bytes=5).read(
                "report.html", "report.html", 9
            )
