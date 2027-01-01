"""The harness adapter, against synthetic runs built the way its workflow uploads them."""

import copy
import io
import json
import zipfile

import adapters
from adapters.base import PROVIDES
from drivers.artifacts import InMemoryArtifactSource

ROOT_SHA = "9a1c0e5b7d"
SUB_SHA = "4d2e8f6a0c"
BRANCH_SHA = "c3d4e5f607"
ZIP = "trio-e2e-555"
MiB = 1024 * 1024


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def as_json(value) -> str:
    return json.dumps(value)


ROOT_PR_GIT = {
    "app": "trio",
    "pr": "nightscout/Trio#9001",
    "branch": "example-dev:some-branch",
    "sha": ROOT_SHA,
    "submodules": {"TandemKit": "3eec92f5ab"},
}
SUBMODULE_PR_GIT = {
    "app": "trio",
    "pr": "jwoglom/TandemKit#9004",
    "branch": "example-dev:other-branch",  # the submodule PR's head, not the app's
    "trio_branch": "feat/example",
    "submodule_pr": {
        "kind": "submodule",
        "slug": "jwoglom/TandemKit",
        "number": 9004,
        "submodule": "TandemKit",
        "trio_branch": "feat/example",
    },
    "submodule_overrides": [
        {
            "name": "TandemKit",
            "ref": "pull/9004/head",
            "url": "https://github.com/jwoglom/TandemKit.git",
            "pr": None,
        }
    ],
    "sha": BRANCH_SHA,
    "submodules": {"LoopKit": "babddf0453", "TandemKit": SUB_SHA},
}


def run_json(git=None, **extra) -> dict:
    meta = {"status": "passed", "app": "trio", "summary": "The run ended normally."}
    meta["build"] = {"app": "trio", "git": copy.deepcopy(ROOT_PR_GIT if git is None else git)}
    return meta | extra


HIGHLIGHTS = {
    "verdict": "works",
    "summary": "The override name shows.",
    "highlights": [{"screenshot": "screenshots/01.png", "caption": "x"}],
}


def run_zip(meta=None, highlights=None, agent_summary=None, **members) -> bytes:
    files: dict[str, bytes | str] = {}
    if meta is not None:
        files["run.json"] = meta if isinstance(meta, (str, bytes)) else as_json(meta)
    if highlights is not None:
        files["highlights.json"] = (
            highlights if isinstance(highlights, (str, bytes)) else as_json(highlights)
        )
    if agent_summary is not None:
        files["agent-summary.md"] = agent_summary
    files |= members
    return make_zip(files)


def collect(artifacts: dict[str, bytes]):
    return adapters.get_adapter("trio_harness").collect(InMemoryArtifactSource(artifacts), None)


def kinds(result) -> list[str]:
    return [problem.kind for problem in result.problems]


def test_the_adapter_provides_everything():
    assert adapters.get_adapter("trio_harness").provides == PROVIDES


def test_a_complete_run_with_highlights():
    result = collect(
        {
            ZIP: run_zip(run_json(), HIGHLIGHTS, "Agent says hi."),
            "report.html": b"<p>report</p>",
            "comment.md": b"### comment",
        }
    )
    assert result.verdict == "works"
    assert result.summary == "The override name shows."
    assert result.report == b"<p>report</p>"
    assert result.comment == "### comment"
    assert result.tested == [{"repo": "nightscout/Trio", "sha": ROOT_SHA}]
    assert result.problems == ()


def test_the_verdict_is_read_the_way_the_harness_reads_it():
    result = collect({ZIP: run_zip(run_json(), {**HIGHLIGHTS, "verdict": " Broken "})})
    assert result.verdict == "broken"
    inconclusive = collect({ZIP: run_zip(run_json(), {**HIGHLIGHTS, "verdict": "inconclusive"})})
    assert inconclusive.verdict == "inconclusive"


def test_a_partial_verdict_comes_with_its_gap():
    review = {**HIGHLIGHTS, "verdict": "partial", "gap": "`Profile`  switching\nnot tested. "}
    result = collect({ZIP: run_zip(run_json(), review)})
    assert (result.verdict, result.gap) == ("partial", "Profile switching not tested")
    assert collect({ZIP: run_zip(run_json(), {**review, "verdict": "works"})}).gap == ""


def test_highlights_without_a_summary_borrow_the_run_summary():
    result = collect({ZIP: run_zip(run_json(), {"verdict": "works", "highlights": []})})
    assert result.verdict == "works"
    assert result.summary == "Run status: passed.\n\nThe run ended normally."


class TestWithoutHighlights:
    def test_the_verdict_is_empty_and_the_summary_is_the_runs(self):
        result = collect({ZIP: run_zip(run_json(status="failed", summary="Build broke."))})
        assert result.verdict is None
        assert result.summary == "Run status: failed.\n\nBuild broke."
        assert result.problems == ()  # no review step is a normal outcome

    def test_the_agent_summary_stands_in_only_without_a_run_summary(self):
        meta = run_json()
        del meta["summary"]
        result = collect({ZIP: run_zip(meta, agent_summary="The agent walked the screens.")})
        assert result.summary == "Run status: passed.\n\nThe agent walked the screens."
        with_summary = collect({ZIP: run_zip(run_json(), agent_summary="Not used.")})
        assert "Not used" not in with_summary.summary

    def test_a_status_alone_is_still_something(self):
        result = collect({ZIP: run_zip({"status": "failed"})})
        assert result.summary == "Run status: failed."

    def test_a_verdict_that_is_not_one_of_three_is_ignored(self):
        result = collect({ZIP: run_zip(run_json(), {**HIGHLIGHTS, "verdict": "great"})})
        assert result.verdict is None
        assert result.summary.startswith("Run status: passed.")
        assert kinds(result) == ["invalid"]


class TestReportAndComment:
    def test_the_unzipped_files_win_over_the_zips(self):
        zipped = run_zip(
            run_json(), HIGHLIGHTS, **{"report.html": "<p>from zip</p>", "comment.md": "zip"}
        )
        result = collect({ZIP: zipped, "report.html": b"<p>raw</p>", "comment.md": b"raw"})
        assert result.report == b"<p>raw</p>" and result.comment == "raw"

    def test_the_zips_files_are_the_fallback(self):
        zipped = run_zip(
            run_json(), HIGHLIGHTS, **{"report.html": "<p>from zip</p>", "comment.md": "zip"}
        )
        result = collect({ZIP: zipped})
        assert result.report == b"<p>from zip</p>" and result.comment == "zip"
        assert result.problems == ()

    def test_neither_is_not_a_problem_by_itself(self):
        result = collect({ZIP: run_zip(run_json(), HIGHLIGHTS)})
        assert result.report is None and result.comment is None and result.problems == ()

    def test_an_unzipped_file_alone_is_enough_even_with_no_run_artifact(self):
        result = collect({"report.html": b"<p>raw</p>"})
        assert result.report == b"<p>raw</p>"
        assert result.verdict is None and result.tested == []
        assert kinds(result) == ["missing"]

    def test_an_oversized_unzipped_report_is_too_large_and_not_replaced_by_the_zips(self):
        zipped = run_zip(run_json(), HIGHLIGHTS, **{"report.html": "<p>small</p>"})
        result = collect({ZIP: zipped, "report.html": b"\0" * (26 * MiB)})
        assert result.report is None
        assert result.verdict == "works"
        assert kinds(result) == ["too_large"]

    def test_an_oversized_member_in_the_zip_is_too_large(self):
        zipped = make_zip({"run.json": as_json(run_json()), "report.html": b"\0" * (26 * MiB)})
        result = collect({ZIP: zipped})
        assert result.report is None and kinds(result) == ["too_large"]
        assert result.summary.startswith("Run status")

    def test_a_comment_is_plain_text(self):
        result = collect({ZIP: run_zip(run_json()), "comment.md": b"hi\x00 there\xff"})
        assert result.comment == "hi there�"


class TestFindingTheRunArtifact:
    def test_the_build_log_artifact_is_not_the_run(self):
        result = collect(
            {
                ZIP: run_zip(run_json(), HIGHLIGHTS),
                "trio-e2e-555-build-log": make_zip({"run.json": as_json({"status": "x"})}),
            }
        )
        assert result.verdict == "works"

    def test_other_names_are_not_the_run(self):
        for name in ("e2e-5", "trio-e2e-", "trio-e2e-5x", "Trio-e2e-5", "trio-e2e-5/../x", "run"):
            result = collect({name: run_zip(run_json(), HIGHLIGHTS)})
            assert result.verdict is None and kinds(result) == ["missing"], name

    def test_the_newest_run_wins_if_there_are_several(self):
        older = run_zip(run_json(), {**HIGHLIGHTS, "summary": "older"})
        newer = run_zip(run_json(), {**HIGHLIGHTS, "summary": "newer"})
        result = collect({"trio-e2e-99": newer, "trio-e2e-100": older, "trio-e2e-9": older})
        assert result.summary == "older"  # 100 is the newest number, not the last name

    def test_another_app_is_found_and_its_repo_used(self):
        meta = run_json({"app": "loop", "branch": "dev", "sha": ROOT_SHA}, app="loop")
        result = collect({"loop-e2e-7": run_zip(meta, HIGHLIGHTS)})
        assert result.tested == [{"repo": "LoopKit/LoopWorkspace", "sha": ROOT_SHA}]

    def test_the_app_comes_from_the_artifact_name_when_run_json_omits_it(self):
        meta = {"status": "passed", "build": {"git": {"branch": "dev", "sha": ROOT_SHA}}}
        result = collect({"loop-e2e-7": run_zip(meta)})
        assert result.tested == [{"repo": "LoopKit/LoopWorkspace", "sha": ROOT_SHA}]


class TestTested:
    def built_from(self, git):
        return collect({ZIP: run_zip(run_json(git))}).tested

    def test_a_pull_request_on_the_app_itself(self):
        assert self.built_from(ROOT_PR_GIT) == [{"repo": "nightscout/Trio", "sha": ROOT_SHA}]

    def test_a_pull_request_on_a_submodule(self):
        assert self.built_from(SUBMODULE_PR_GIT) == [
            {"repo": "nightscout/Trio", "sha": BRANCH_SHA},
            {"repo": "jwoglom/TandemKit", "sha": SUB_SHA},
        ]

    def test_a_submodule_override_names_its_repo_by_pr_or_url(self):
        git = {
            "pr": "nightscout/Trio#1",
            "sha": ROOT_SHA,
            "submodules": {"A": "aaaaaaa", "B": "bbbbbbb", "C": "ccccccc", "D": "ddddddd"},
            "submodule_overrides": [
                {"name": "A", "ref": "pr/5", "url": None, "pr": "org/a-kit#5"},
                {"name": "B", "ref": "main", "url": "git@github.com:org/b-kit.git"},
                {"name": "C", "ref": "main", "url": "https://gitlab.com/org/c-kit"},
                {"name": "D", "ref": "abcdef0123", "url": None, "pr": None},
            ],
        }
        assert self.built_from(git) == [
            {"repo": "nightscout/Trio", "sha": ROOT_SHA},
            {"repo": "org/a-kit", "sha": "aaaaaaa"},
            {"repo": "org/b-kit", "sha": "bbbbbbb"},
        ]  # C is not on GitHub and D names nothing: left out

    def test_an_override_with_no_recorded_commit_is_left_out(self):
        git = copy.deepcopy(SUBMODULE_PR_GIT)
        del git["submodules"]["TandemKit"]
        assert self.built_from(git) == [{"repo": "nightscout/Trio", "sha": BRANCH_SHA}]

    def test_a_branch_run(self):
        assert self.built_from({"branch": "feat/x", "sha": ROOT_SHA}) == [
            {"repo": "nightscout/Trio", "sha": ROOT_SHA}
        ]
        assert self.built_from({"branch": "someone/Trio:feat/x", "sha": ROOT_SHA}) == [
            {"repo": "someone/Trio", "sha": ROOT_SHA}
        ]
        assert self.built_from(
            {"branch": "https://github.com/someone/Trio/tree/feat/x", "sha": ROOT_SHA}
        ) == [{"repo": "someone/Trio", "sha": ROOT_SHA}]

    def test_what_cannot_be_resolved_is_left_out(self):
        assert self.built_from({"branch": "origin:feat/x", "sha": ROOT_SHA}) == []
        assert self.built_from({"sha": ROOT_SHA}) == []  # built as found: no repository to name
        assert self.built_from({"pr": "not a pr", "sha": ROOT_SHA}) == []
        assert self.built_from({"pr": "nightscout/Trio#1"}) == []
        assert self.built_from({"pr": "nightscout/Trio#1", "sha": "xyz"}) == []
        assert self.built_from({"pr": "nightscout/Trio#1", "sha": ["a" * 10]}) == []
        assert self.built_from({"pr": "../Trio#1", "sha": ROOT_SHA}) == []

    def test_a_short_sha_is_kept_as_recorded_in_lower_case(self):
        git = {**ROOT_PR_GIT, "sha": "ABCDEF0123"}
        assert self.built_from(git) == [{"repo": "nightscout/Trio", "sha": "abcdef0123"}]

    def test_cherry_picks_are_noted(self):
        git = {**ROOT_PR_GIT, "cherry_picks": [{"what": "x", "applied": 1, "commits": ["abc"]}]}
        result = collect({ZIP: run_zip(run_json(git))})
        assert result.tested and kinds(result) == ["note"]

    def test_the_real_shape_of_a_submodule_run_is_understood(self):
        # as recorded by a real run: short commits, `pr` of the submodule, `pr: null` override
        assert self.built_from(SUBMODULE_PR_GIT)[0]["repo"] == "nightscout/Trio"


class TestMalformedInput:
    def test_run_json_that_is_not_json(self):
        result = collect({ZIP: run_zip("{not json", HIGHLIGHTS)})
        assert result.verdict == "works" and result.tested == []
        assert kinds(result) == ["invalid"]

    def test_run_json_missing(self):
        result = collect({ZIP: run_zip(None, HIGHLIGHTS)})
        assert result.verdict == "works" and kinds(result) == ["missing"]

    def test_run_json_that_is_a_list(self):
        result = collect({ZIP: run_zip("[1, 2]")})
        assert result.summary == "" and kinds(result) == ["invalid"]

    def test_highlights_that_are_not_json_fall_back_to_the_run(self):
        result = collect({ZIP: run_zip(run_json(), "{oops")})
        assert result.verdict is None and result.summary.startswith("Run status: passed.")
        assert kinds(result) == ["invalid"]

    def test_highlights_with_the_wrong_types(self):
        for highlights in ({"verdict": ["works"], "summary": 5}, [1], "null", {"verdict": None}):
            result = collect({ZIP: run_zip(run_json(), highlights)})
            assert result.verdict is None, highlights

    def test_summary_that_is_not_text(self):
        result = collect({ZIP: run_zip(run_json(summary={"a": 1}, status=["x"]))})
        assert result.summary == "" and result.verdict is None

    def test_build_of_the_wrong_type(self):
        for build in ("text", None, 5, {"git": "text"}, {"git": ["a"]}, {"git": {"submodules": 3}}):
            meta = run_json()
            meta["build"] = build
            assert collect({ZIP: run_zip(meta, HIGHLIGHTS)}).tested == [], build

    def test_overrides_of_the_wrong_type(self):
        for overrides in ("x", [None, 5, "x", {"name": 5}, {"url": "x"}], {"name": "A"}):
            git = {**ROOT_PR_GIT, "submodule_overrides": overrides}
            assert collect({ZIP: run_zip(run_json(git))}).tested == [
                {"repo": "nightscout/Trio", "sha": ROOT_SHA}
            ], overrides

    def test_a_broken_zip_is_survived(self):
        result = collect({ZIP: b"PK\x03\x04 truncated", "report.html": b"<p>raw</p>"})
        assert result.report == b"<p>raw</p>" and result.verdict is None
        assert "invalid" in kinds(result) or "missing" in kinds(result)

    def test_nothing_at_all(self):
        result = collect({})
        assert (result.verdict, result.summary, result.report, result.tested) == (
            None,
            "",
            None,
            [],
        )
        assert kinds(result) == ["missing"]

    def test_deeply_nested_json_is_survived(self):
        result = collect({ZIP: run_zip("[" * 100_000, "[" * 100_000)})
        assert result.verdict is None

    def test_a_summary_is_plain_text_and_capped(self):
        nasty = "ok\x00‮" + "x" * 30_000
        result = collect({ZIP: run_zip(run_json(), {**HIGHLIGHTS, "summary": nasty})})
        assert result.summary.startswith("okxxx") and len(result.summary) <= 10_000
