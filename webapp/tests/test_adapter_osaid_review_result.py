"""The generic result contract (docs/result-contract.md)."""

import io
import json
import zipfile

import pytest

import adapters
from adapters.base import MAX_SUMMARY_CHARS, PROVIDES, Problem
from drivers.artifacts import InMemoryArtifactSource

SHA = "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b"
ARTIFACT = "osaid-review-result"
MiB = 1024 * 1024


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def source_for(doc, **members) -> InMemoryArtifactSource:
    body = doc if isinstance(doc, (bytes, str)) else json.dumps(doc)
    return InMemoryArtifactSource({ARTIFACT: make_zip({"result.json": body, **members})})


def collect(source):
    return adapters.get_adapter("osaid_review_result").collect(source, run=None)


def kinds(result) -> list[str]:
    return [problem.kind for problem in result.problems]


def test_the_adapter_provides_everything_the_contract_can_carry():
    assert adapters.get_adapter("osaid_review_result").provides == PROVIDES


def test_every_key_together():
    result = collect(
        source_for(
            {
                "schema": 1,
                "verdict": "broken",
                "summary": "A button is missing.",
                "tested": [{"repo": "owner/name", "sha": SHA.upper()}],
                "report": "report.html",
                "comment": "comment.md",
            },
            **{"report.html": "<h1>r</h1>", "comment.md": "A *comment*."},
        )
    )
    assert result.verdict == "broken"
    assert result.summary == "A button is missing."
    assert result.tested == [{"repo": "owner/name", "sha": SHA}]
    assert result.report == b"<h1>r</h1>"
    assert result.comment == "A *comment*."
    assert result.problems == ()


def test_schema_alone_is_a_valid_empty_result():
    result = collect(source_for({"schema": 1}))
    assert (result.verdict, result.summary, result.report, result.comment, result.tested) == (
        None,
        "",
        None,
        None,
        [],
    )
    assert result.problems == ()


def test_no_artifact_is_missing():
    result = collect(InMemoryArtifactSource({"something-else": b"x"}))
    assert result.verdict is None and result.report is None
    assert kinds(result) == ["missing"]


def test_an_artifact_without_result_json_is_missing():
    source = InMemoryArtifactSource({ARTIFACT: make_zip({"report.html": "<p>"})})
    assert kinds(collect(source)) == ["missing"]


@pytest.mark.parametrize("schema", [2, 0, "1", 1.0, True, None, [1]])
def test_a_wrong_schema_is_refused_whole(schema):
    doc = {"schema": schema, "verdict": "works", "summary": "x", "report": "report.html"}
    result = collect(source_for(doc, **{"report.html": "<p>"}))
    assert (result.verdict, result.summary, result.report) == (None, "", None)
    assert kinds(result) == ["invalid"]
    assert "schema" in result.problems[0].message


def test_a_missing_schema_is_refused():
    assert kinds(collect(source_for({"verdict": "works"}))) == ["invalid"]


@pytest.mark.parametrize(
    "body", [b"not json", b"[1, 2]", b'"text"', b"null", b"\xff\xfe", b"[" * 100_000]
)
def test_a_result_that_is_not_a_json_object_is_refused(body):
    result = collect(source_for(body))
    assert kinds(result) == ["invalid"]
    assert result.verdict is None


@pytest.mark.parametrize("verdict", ["Works", "pass", "", 1, True, ["works"], {"v": 1}])
def test_a_bad_verdict_is_dropped_and_the_rest_kept(verdict):
    result = collect(source_for({"schema": 1, "verdict": verdict, "summary": "Kept."}))
    assert result.verdict is None
    assert result.summary == "Kept."
    assert kinds(result) == ["invalid"]


@pytest.mark.parametrize(
    ("gap", "kept"),
    [
        ("profile switching not tested", "profile switching not tested"),
        ("x" * 300, "x" * 99 + "…"),
        ("", ""),
        (None, ""),
        (["a list"], ""),
    ],
)
def test_a_partial_verdict_keeps_a_short_gap(gap, kept):
    result = collect(source_for({"schema": 1, "verdict": "partial", "gap": gap}))
    assert (result.verdict, result.gap, result.problems) == ("partial", kept, ())


def test_a_null_verdict_is_just_no_verdict():
    result = collect(source_for({"schema": 1, "verdict": None}))
    assert result.verdict is None and result.problems == ()


def test_a_summary_that_is_not_text_is_dropped():
    result = collect(source_for({"schema": 1, "summary": {"a": 1}}))
    assert result.summary == "" and kinds(result) == ["invalid"]


def test_the_summary_is_plain_text_and_capped():
    nasty = "line one\r\nline\x00 two\x1b[31m ‮evil⁩\ttab"
    result = collect(source_for({"schema": 1, "summary": nasty}))
    assert result.summary == "line one\nline two[31m evil\ttab"
    long = collect(source_for({"schema": 1, "summary": "x" * 50_000}))
    assert len(long.summary) == MAX_SUMMARY_CHARS


def test_bad_tested_entries_are_dropped_one_by_one():
    tested = [
        {"repo": "owner/name", "sha": SHA},
        {"repo": "owner/name", "sha": SHA[:10]},  # abbreviated: the contract wants all 40
        {"repo": "owner/name", "sha": "g" * 40},
        {"repo": "no-slash", "sha": SHA},
        {"repo": "a/b/c", "sha": SHA},
        {"repo": "../x", "sha": SHA},
        {"repo": "owner/name"},
        {"repo": 5, "sha": SHA},
        "owner/name@" + SHA,
        None,
        {"repo": "other/repo", "sha": SHA, "extra": "ignored"},
        {"repo": "owner/name", "sha": SHA},  # a repeat: kept once, not a problem
    ]
    result = collect(source_for({"schema": 1, "tested": tested}))
    assert result.tested == [
        {"repo": "owner/name", "sha": SHA},
        {"repo": "other/repo", "sha": SHA},
    ]
    assert kinds(result) == ["invalid"] * 9


def test_tested_that_is_not_a_list_is_dropped():
    result = collect(source_for({"schema": 1, "tested": {"repo": "owner/name", "sha": SHA}}))
    assert result.tested == [] and kinds(result) == ["invalid"]


def test_too_many_tested_entries_are_cut():
    entries = [{"repo": f"owner/r{i}", "sha": SHA} for i in range(30)]
    result = collect(source_for({"schema": 1, "tested": entries}))
    assert len(result.tested) == 20 and kinds(result) == ["invalid"]


def test_a_report_or_comment_that_is_named_but_absent_is_missing_and_the_rest_kept():
    doc = {"schema": 1, "verdict": "works", "report": "report.html", "comment": "comment.md"}
    result = collect(source_for(doc))
    assert result.verdict == "works"
    assert result.report is None and result.comment is None
    assert kinds(result) == ["missing", "missing"]
    only_comment = collect(source_for(doc, **{"comment.md": "hi"}))
    assert only_comment.comment == "hi" and kinds(only_comment) == ["missing"]


def test_an_empty_report_is_no_report():
    result = collect(source_for({"schema": 1, "report": "report.html"}, **{"report.html": ""}))
    assert result.report is None


class Recording:
    def __init__(self, inner):
        self.inner = inner
        self.reads: list[tuple[str, str]] = []

    def names(self):
        return self.inner.names()

    def read(self, artifact, member, max_bytes):
        self.reads.append((artifact, member))
        return self.inner.read(artifact, member, max_bytes)


@pytest.mark.parametrize(
    "name",
    [
        "../report.html",
        "sub/report.html",
        "/etc/passwd",
        "..",
        "a..b/c",
        "a\\b.html",
        ".hidden",
        "result.json",
        "",
        " report.html",
        "report.html\n",
        "x" * 101,
        5,
        ["report.html"],
    ],
)
def test_path_like_member_names_are_refused_and_never_looked_up(name):
    inner = source_for({"schema": 1, "report": name, "comment": name}, **{"report.html": "<p>"})
    source = Recording(inner)
    result = collect(source)
    assert result.report is None and result.comment is None
    assert source.reads == [(ARTIFACT, "result.json")]
    assert kinds(result) == ["invalid", "invalid"]


def test_a_report_over_the_cap_is_too_large_and_the_verdict_survives():
    doc = json.dumps({"schema": 1, "verdict": "works", "report": "r.html"})
    blob = make_zip({"result.json": doc, "r.html": b"\0" * (26 * MiB)})
    assert len(blob) < 100_000
    result = collect(InMemoryArtifactSource({ARTIFACT: blob}))
    assert result.verdict == "works" and result.report is None
    assert result.problems == (Problem("too_large", "The report is too large to read."),)


def test_an_oversized_result_json_is_too_large():
    blob = make_zip({"result.json": b" " * (2 * MiB)})
    result = collect(InMemoryArtifactSource({ARTIFACT: blob}))
    assert kinds(result) == ["too_large"] and result.verdict is None


def test_an_artifact_over_the_source_limit_is_too_large_not_an_error():
    source = InMemoryArtifactSource({ARTIFACT: b"x" * 500}, max_artifact_bytes=100)
    assert kinds(collect(source)) == ["too_large"]
