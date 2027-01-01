"""The canned artifacts local mode serves: each set collects into the result it is meant to."""

import filecmp
import importlib.util
import re
from pathlib import Path

import pytest

import adapters
from adapters.base import clean_text, sha_matches
from drivers.artifacts import DirectoryArtifactSource

ROOT = Path(__file__).resolve().parent.parent / "fixtures" / "artifacts"
APP_SHA = "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b"
BRANCH_SHA = "c3d4e5f60718293a4b5c6d7e8f9012a3b4c5d6e7"
SUBMODULE_SHA = "4d2e8f6a0c1b3957e8d7c6b5a4f3e2d1c0b9a8f7"

EXPECTED = {
    ("trio_harness", "works"): {
        "verdict": "works",
        "tested": [{"repo": "nightscout/Trio", "sha": APP_SHA[:10]}],
        "comment": True,
    },
    ("trio_harness", "partial"): {
        "verdict": "partial",
        "gap": "Dynamic Island not checked",
        "tested": [{"repo": "nightscout/Trio", "sha": APP_SHA[:10]}],
        "comment": True,
    },
    ("trio_harness", "broken"): {
        "verdict": "broken",
        "tested": [
            {"repo": "nightscout/Trio", "sha": BRANCH_SHA[:10]},
            {"repo": "jwoglom/TandemKit", "sha": SUBMODULE_SHA[:10]},
        ],
        "comment": True,
    },
    ("trio_harness", "inconclusive"): {
        "verdict": "inconclusive",
        "tested": [{"repo": "nightscout/Trio", "sha": APP_SHA[:10]}],
        "comment": True,
    },
    ("trio_harness", "no-verdict"): {
        "verdict": None,
        "tested": [{"repo": "nightscout/Trio", "sha": APP_SHA[:10]}],
        "comment": True,
    },
    ("osaid_review_result", "works"): {
        "verdict": "works",
        "tested": [{"repo": "nightscout/Trio", "sha": APP_SHA}],
        "comment": True,
    },
    ("osaid_review_result", "report-only"): {"verdict": None, "tested": [], "comment": False},
}


def fixture_sets() -> list[tuple[str, str]]:
    return sorted(
        (adapter.name, outcome.name)
        for adapter in ROOT.iterdir()
        if adapter.is_dir()
        for outcome in adapter.iterdir()
        if outcome.is_dir()
    )


def test_every_fixture_set_is_expected_and_every_expectation_has_a_set():
    assert fixture_sets() == sorted(EXPECTED)


@pytest.mark.parametrize(("adapter_key", "outcome"), sorted(EXPECTED))
def test_a_fixture_set_collects_into_its_outcome(adapter_key, outcome):
    expected = EXPECTED[adapter_key, outcome]
    source = DirectoryArtifactSource(ROOT / adapter_key / outcome)
    result = adapters.get_adapter(adapter_key).collect(source, None)
    assert result.verdict == expected["verdict"] and result.gap == expected.get("gap", "")
    assert result.tested == expected["tested"]
    assert result.problems == ()
    assert result.report and result.report.startswith(b"<!doctype html>")
    assert (result.comment is not None) == expected["comment"]
    if expected["verdict"] or adapter_key == "trio_harness":
        assert result.summary and result.summary == clean_text(result.summary)


def test_the_run_without_a_verdict_says_how_the_run_ended():
    source = DirectoryArtifactSource(ROOT / "trio_harness" / "no-verdict")
    result = adapters.get_adapter("trio_harness").collect(source, None)
    assert result.summary.startswith("Run status: failed.")


def test_the_harness_sets_look_like_its_uploads():
    works = DirectoryArtifactSource(ROOT / "trio_harness" / "works")
    assert works.names() == ["comment.md", "report.html", "trio-e2e-100000000001"]
    no_verdict = DirectoryArtifactSource(ROOT / "trio_harness" / "no-verdict")
    assert no_verdict.names() == ["trio-e2e-100000000004"]  # report and comment only in the zip


def test_the_tested_commits_are_recognised_as_the_pull_requests_heads():
    tested = EXPECTED["trio_harness", "works"]["tested"][0]["sha"]
    assert sha_matches(tested, APP_SHA)
    assert not sha_matches(tested, BRANCH_SHA)


@pytest.mark.parametrize(("adapter_key", "outcome"), sorted(EXPECTED))
def test_reports_are_self_contained(adapter_key, outcome):
    for path in (ROOT / adapter_key / outcome).rglob("report.html"):
        page = path.read_text(encoding="utf-8")
        assert not re.search(r"<script|javascript:|\son\w+\s*=|<iframe|<link|@import", page, re.I)
        assert not re.search(r"https?://|//[a-z0-9.-]+\.[a-z]", page.replace("w3.org", ""), re.I)
        assert "url(" not in page


def test_the_committed_fixtures_are_what_the_generator_writes(tmp_path):
    spec = importlib.util.spec_from_file_location("fixture_generator", ROOT / "generate.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    generator.generate(tmp_path)

    def compare(left: Path, right: Path) -> None:
        comparison = filecmp.dircmp(left, right)
        assert not comparison.left_only and not comparison.right_only, (left, comparison)
        assert not comparison.diff_files and not comparison.funny_files, (left, comparison)
        for name in comparison.subdirs:
            compare(left / name, right / name)

    for adapter_key in ("trio_harness", "osaid_review_result"):
        compare(tmp_path / adapter_key, ROOT / adapter_key)
