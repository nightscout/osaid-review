"""The fixture gateway's pull request reads: invented histories that agree with each other."""

import hashlib
import itertools
import os
import re
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from github import GitHubUnavailable, NotFound
from github.fixture_records import body_to_html
from github.fixtures import FixtureGateway, simulate_outage
from github.gateway import MEDIA_TYPES, REVIEW_DECISIONS, ROLLUP_STATES
from pulls import joblog
from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parent.parent
HAND = "jwoglom/TandemKit"  # its #9004 is the hand-written history
HAND_NUMBER = 9004
IMAGE = (
    "https://private-user-images.githubusercontent.com/4100001/"
    "392150001-5e8b1c7a-2d94-4f60-b3a1-9c7d0e4f6a82.png?jwt=invented-token-for-local-demo"
)
VIDEO = (
    "https://private-user-images.githubusercontent.com/4100001/"
    "392150002-a3f94d17-6c08-4e5b-8d21-b70c5e9a1f34.mp4?jwt=invented-token-for-local-demo"
)


def build() -> FixtureGateway:
    return FixtureGateway.from_path(SHIPPED_FIXTURES, {}, now=NOW, pulls_path=SHIPPED_PULL_FIXTURES)


@pytest.fixture(scope="module")
def gw() -> FixtureGateway:
    return build()


def all_pulls(gw):
    return [(p.repo, p.number) for p in gw.pulls]


def reads(gw: FixtureGateway, repo: str, number: int) -> dict:
    """Every read about one pull request, for comparing two gateways."""
    commits = gw.pull_commits(repo, number)
    out = {
        "detail": gw.get_pull_detail(repo, number),
        "timeline": gw.pull_timeline(repo, number),
        "commits": commits,
        "files": gw.pull_files(repo, number),
        "threads": gw.review_threads(repo, number),
    }
    for commit in commits:
        out[commit.sha] = (gw.commit_diff(repo, commit.sha), gw.commit_checks(repo, commit.sha))
        for run in out[commit.sha][1].runs:
            out[run.id] = (
                gw.check_annotations(repo, run.id),
                gw.job_steps(repo, run.id),
                gw.job_log(repo, run.id),
            )
    return out


# ---------------------------------------------------------------- the same every time


def test_two_gateways_give_the_same_answers():
    first, second = build(), build()
    for repo, number in all_pulls(first):
        assert reads(first, repo, number) == reads(second, repo, number)
    for repo in {p.repo for p in first.pulls if p.state == "open"}:
        assert first.row_facts(repo) == second.row_facts(repo)


def test_a_new_process_gives_the_same_answers():
    """No clock, no hash randomisation: another interpreter, another hash seed, same history."""
    code = (
        "import hashlib, django\n"
        "django.setup()\n"
        "from datetime import UTC, datetime\n"
        "from github.fixtures import FixtureGateway\n"
        f"gw = FixtureGateway.from_path({str(SHIPPED_FIXTURES)!r}, {{}}, "
        f"now=datetime(2026, 11, 25, 12, tzinfo=UTC), pulls_path={str(SHIPPED_PULL_FIXTURES)!r})\n"
        "text = repr([(gw.pull_commits(p.repo, p.number), gw.pull_files(p.repo, p.number))\n"
        "             for p in gw.pulls])\n"
        "print(hashlib.sha256(text.encode()).hexdigest())\n"
    )
    digests = set()
    for seed in ("1", "2"):
        env = {
            **os.environ,
            "PYTHONHASHSEED": seed,
            "DJANGO_SETTINGS_MODULE": "osaid_review.settings_test",
        }
        done = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        digests.add(done.stdout.strip())
    local = build()
    text = repr(
        [
            (local.pull_commits(p.repo, p.number), local.pull_files(p.repo, p.number))
            for p in local.pulls
        ]
    )
    digests.add(hashlib.sha256(text.encode()).hexdigest())
    assert len(digests) == 1


def test_the_old_data_alone_still_makes_a_working_gateway():
    with SHIPPED_FIXTURES.open("rb") as handle:
        data = tomllib.load(handle)
    old = FixtureGateway.from_data(data, {}, now=NOW)
    pull = old.get_pull(HAND, HAND_NUMBER)
    commits = old.pull_commits(HAND, HAND_NUMBER)
    assert commits[-1].sha == pull.head_sha
    with pytest.raises(NotFound):
        old.fetch_media(IMAGE)  # no media were given


# ---------------------------------------------------------------- each agrees with itself


def hunks_are_well_formed(patch: str) -> None:
    """Every hunk header's counts are the lines that follow it."""
    lines = patch.split("\n")
    index = 0
    while index < len(lines):
        header = re.fullmatch(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*", lines[index])
        assert header, f"expected a hunk header, got {lines[index]!r}"
        old = int(header.group(2) if header.group(2) is not None else 1)
        new = int(header.group(4) if header.group(4) is not None else 1)
        index += 1
        while (old or new) and index < len(lines):
            sign = lines[index][:1]
            assert sign in (" ", "+", "-"), f"bad line {lines[index]!r}"
            old -= sign in (" ", "-")
            new -= sign in (" ", "+")
            index += 1
        assert (old, new) == (0, 0)


def new_lines(patch: str) -> set[int]:
    """The line numbers of the new file that the patch shows."""
    shown, number = set(), 0
    for line in patch.split("\n"):
        header = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
        if header:
            number = int(header.group(1))
        elif line[:1] in (" ", "+"):
            shown.add(number)
            number += 1
    return shown


def classify(checks) -> tuple[int, int, int]:
    """(failed, running, passed), worked out afresh from GitHub's words."""
    failed = running = passed = 0
    for run in checks.runs:
        if run.status in ("queued", "in_progress", "waiting", "requested", "pending"):
            running += 1
        elif run.conclusion in ("success", "neutral", "skipped"):
            passed += 1
        else:
            failed += 1
    for status in checks.statuses:
        if status.state == "pending":
            running += 1
        elif status.state == "success":
            passed += 1
        else:
            failed += 1
    return failed, running, passed


@pytest.mark.parametrize("repo,number", all_pulls(build()))
def test_a_pull_request_agrees_with_itself(gw, repo, number):
    info = gw.get_pull(repo, number)
    detail = gw.get_pull_detail(repo, number)
    commits = gw.pull_commits(repo, number)
    files = gw.pull_files(repo, number)
    timeline = gw.pull_timeline(repo, number)

    assert detail.info == info
    assert 1 <= len(commits) <= 3
    assert commits[-1].sha == info.head_sha
    assert all(len(c.sha) == 40 and set(c.sha) <= set("0123456789abcdef") for c in commits)
    for earlier, later in itertools.pairwise(commits):
        assert later.parents == (earlier.sha,)
        assert earlier.committed_at <= later.committed_at
    assert commits[-1].committed_at <= info.updated_at
    assert all(c.authored_at <= c.committed_at and c.committed_at.tzinfo for c in commits)
    assert detail.created_at <= info.updated_at
    assert detail.body_html or not info.body

    # the totals are the files'
    assert detail.commits == len(commits)
    assert detail.changed_files == len(files.files)
    assert detail.additions == sum(f.additions for f in files.files)
    assert detail.deletions == sum(f.deletions for f in files.files)
    for change in files.files:
        hunks_are_well_formed(change.patch)
        assert (change.additions, change.deletions) == (
            sum(line.startswith("+") for line in change.patch.split("\n")),
            sum(line.startswith("-") for line in change.patch.split("\n")),
        )

    # a commit's diff and every range of commits
    for i, first in enumerate(commits):
        base = first.parents[0]
        for j, last in enumerate(commits[i:], i):
            changed = gw.compare_files(repo, base, last.sha)
            assert changed.files
            if i == j:
                assert changed == gw.commit_diff(repo, last.sha).files
            if (i, j) == (0, len(commits) - 1):
                assert changed == files
        diff = gw.commit_diff(repo, first.sha)
        assert diff.commit == first and diff.files.files
    assert gw.compare_files(repo, commits[-1].sha, commits[-1].sha).files == ()

    # the conversation: every commit once, with its checks, and the counts
    events = timeline.events
    assert [e.at for e in events] == sorted(e.at for e in events)
    committed = [e for e in events if e.kind == "commit"]
    assert [e.sha for e in committed] == [c.sha for c in commits]
    for event, commit in zip(committed, commits, strict=True):
        assert event.message == commit.message and event.at == commit.committed_at
        checks = gw.commit_checks(repo, commit.sha)
        failed, running, passed = classify(checks)
        expected = "failure" if failed else "pending" if running else "success" if passed else ""
        assert event.checks == expected
    threads = gw.review_threads(repo, number)
    assert detail.comments == sum(e.kind == "comment" for e in events) + sum(
        len(t.comments) for t in threads
    )
    for event in events:
        assert event.actor_is_bot is False or event.actor.endswith("[bot]")
        if event.kind == "review":
            assert event.review_state in ("approved", "changes_requested", "commented")
    for thread in threads:
        patch = {f.path: f.patch for f in files.files}[thread.path]
        assert thread.line in new_lines(patch)
        assert thread.commit_sha in {c.sha for c in commits}
        assert thread.comments
    assert (detail.merged_at is not None) == info.merged
    assert (detail.closed_at is not None) == (info.state == "closed")
    assert any(e.kind == "merged" for e in events) == info.merged


@pytest.mark.parametrize("repo,number", all_pulls(build()))
def test_checks_and_what_hangs_off_them_agree(gw, repo, number):
    for commit in gw.pull_commits(repo, number):
        checks = gw.commit_checks(repo, commit.sha)
        assert checks.sha == commit.sha
        assert len({run.id for run in checks.runs}) == len(checks.runs)
        for run in checks.runs:
            assert run.is_actions and run.html_url.startswith("https://github.com/")
            notes = gw.check_annotations(repo, run.id)
            assert len(notes) == run.annotation_count
            steps = gw.job_steps(repo, run.id)
            log = gw.job_log(repo, run.id)
            assert (run.status == "queued") == (not steps and log is None)
            assert [s.number for s in steps] == list(range(1, len(steps) + 1))
            if run.status == "completed":
                assert run.conclusion and run.started_at and run.completed_at
                assert all(s.status == "completed" for s in steps)
                if run.conclusion == "failure":
                    assert any(s.conclusion == "failure" for s in steps)
            else:
                assert not run.conclusion and run.completed_at is None
            if log is not None:  # stamped as GitHub does, in order, within the job's time
                times = [line.at for line in joblog.read(log)]
                assert log.cut and None not in times and times == sorted(times)
                assert run.started_at <= times[0]
                assert run.completed_at is None or times[-1] <= run.completed_at
        for status in checks.statuses:
            assert status.state in ("success", "failure", "error", "pending")


def test_row_facts_match_the_head_commit_of_each_open_pull_request(gw):
    for repo in sorted({p.repo for p in gw.pulls}):
        page = gw.row_facts(repo)
        open_pulls = sorted(
            (p for p in gw.pulls if p.repo == repo and p.state == "open"),
            key=lambda p: p.updated_at,
            reverse=True,
        )
        assert page.complete
        assert list(page.facts) == [p.number for p in open_pulls]  # most recently updated first
        for info in open_pulls:
            facts = page.facts[info.number]
            detail = gw.get_pull_detail(repo, info.number)
            checks = gw.commit_checks(repo, info.head_sha)
            assert facts.head_sha == info.head_sha
            assert (facts.failed, facts.running, facts.passed) == classify(checks)
            assert facts.checks in (*ROLLUP_STATES, "")
            assert (facts.checks == "") == (not checks.runs and not checks.statuses)
            assert facts.review in (*REVIEW_DECISIONS, "")
            assert facts.comments == detail.comments
            assert (facts.additions, facts.deletions) == (detail.additions, detail.deletions)


def test_the_shipped_data_shows_every_state_of_the_checks(gw):
    seen = set()
    for repo in sorted({p.repo for p in gw.pulls}):
        for facts in gw.row_facts(repo).facts.values():
            seen.add(facts.checks)
    assert seen == {"success", "failure", "pending", ""}


# ---------------------------------------------------------------- the hand-written history


def test_the_hand_written_pull_request_has_three_commits_ending_at_its_head(gw):
    commits = gw.pull_commits(HAND, HAND_NUMBER)
    assert [c.sha[:7] for c in commits] == ["a17c3d0", "e02d6b1", "4d2e8f6"]
    assert commits[-1].sha == gw.get_pull(HAND, HAND_NUMBER).head_sha
    assert [c.message.split("\n")[0] for c in commits] == [
        "Add the last-contact row",
        "Format the time as relative",
        "Say “Waiting for pump” before the first status",
    ]
    assert commits[0].parents == ("b3c9e41f07d25a68c1e0f9b4a73d52e8061c4f9a",)
    assert {c.author_login for c in commits} == {"example-dev"}


def test_the_hand_written_conversation_has_every_kind_of_body(gw):
    detail = gw.get_pull_detail(HAND, HAND_NUMBER)
    assert detail.body_html.startswith('<p dir="auto">Adds a <strong>Last contact</strong>')
    assert "<h3" in detail.body_html and "<ol" in detail.body_html
    events = gw.pull_timeline(HAND, HAND_NUMBER).events
    talk = [e for e in events if e.kind != "commit"]
    assert [(e.kind, e.actor, e.review_state) for e in talk] == [
        ("review", "another-example", "changes_requested"),
        ("comment", "example-dev", ""),
        ("comment", "github-actions[bot]", ""),
        ("comment", "example-dev", ""),
        ("review", "another-example", "approved"),
    ]
    review, long_comment, bot, rerun, _approval = talk
    assert review.review_comments == 2 and bot.actor_is_bot
    assert 'class="highlight highlight-source-swift notranslate' in review.body_html
    html = long_comment.body_html
    assert '<ul class="contains-task-list">' in html
    assert html.count('<li class="task-list-item">') == 3 and html.count('checked=""') == 2
    assert 'class="user-mention notranslate"' in html and ">@another-example</a>" in html
    assert re.search(
        r'<a target="_blank" rel="noopener noreferrer" href="https://private-user-images', html
    )
    assert re.search(
        r'<video src="https://private-user-images\.githubusercontent\.com/\S+\.mp4\?jwt=', html
    )
    assert 'data-canonical-src="https://github.com/user-attachments/assets/' in html
    assert "<pre" in rerun.body_html and "<code>" in rerun.body_html
    assert detail.comments == 3 + 4  # three comments, four on the code
    assert (detail.additions, detail.deletions, detail.changed_files, detail.commits) == (
        51,
        1,
        4,
        3,
    )


def test_the_hand_written_threads(gw):
    open_thread, resolved = gw.review_threads(HAND, HAND_NUMBER)
    assert (open_thread.path, open_thread.line, open_thread.resolved, open_thread.side) == (
        "TandemKit/Settings/PumpSettingsView.swift",
        114,
        False,
        "RIGHT",
    )
    assert [c.author for c in open_thread.comments] == ["another-example", "example-dev"]
    assert (resolved.path, resolved.line, resolved.resolved) == (
        "TandemKit/Settings/LastContactRow.swift",
        9,
        True,
    )
    assert open_thread.html_url == open_thread.comments[0].html_url
    assert all(not t.outdated for t in (open_thread, resolved))
    # line 114 of the new PumpSettingsView is the added row; line 9 of LastContactRow the timer
    files = {f.path: f for f in gw.pull_files(HAND, HAND_NUMBER).files}
    assert 114 in new_lines(files[open_thread.path].patch)
    assert "LastContactRow(lastContact" in files[open_thread.path].patch
    assert files[resolved.path].patch.split("\n")[1 + 9 - 1] == (
        "+    private let timer = Timer.publish(every: 60, on: .main, in: .common).autoconnect()"
    )


def test_checks_per_commit_of_the_hand_written_pull_request(gw):
    first, second, head = gw.pull_commits(HAND, HAND_NUMBER)
    nothing = gw.commit_checks(HAND, first.sha)
    assert (nothing.runs, nothing.statuses) == ((), ())
    assert classify(gw.commit_checks(HAND, second.sha)) == (2, 0, 3)
    checks = gw.commit_checks(HAND, head.sha)
    assert classify(checks) == (1, 1, 4)
    assert [s.context for s in checks.statuses] == ["DCO"]
    assert {(r.workflow, r.name) for r in checks.runs} == {
        ("lint", "SwiftLint"),
        ("build", "TandemKit (iOS 18)"),
        ("build", "TandemKit (iOS 17)"),
        ("test", "unit tests (iOS 18)"),
        ("CodeQL", "analyze (swift)"),
    }
    assert checks.awaiting_approval == 0
    timeline = {
        e.sha: e.checks for e in gw.pull_timeline(HAND, HAND_NUMBER).events if e.kind == "commit"
    }
    assert list(timeline.values()) == ["", "failure", "failure"]


def test_the_lint_check_has_its_annotations_steps_and_log(gw):
    head = gw.pull_commits(HAND, HAND_NUMBER)[-1]
    lint = next(r for r in gw.commit_checks(HAND, head.sha).runs if r.name == "SwiftLint")
    assert (lint.status, lint.conclusion, lint.annotation_count) == ("completed", "failure", 3)
    notes = gw.check_annotations(HAND, lint.id)
    assert [(n.path, n.start_line, n.level) for n in notes] == [
        ("TandemKit/Settings/LastContactRow.swift", 22, "failure"),
        ("TandemKit/Settings/PumpSettingsView.swift", 118, "failure"),
        (".github", 13, "failure"),  # GitHub's own, for its exit-code line
    ]
    assert "line_length" in notes[0].message and "trailing_whitespace" in notes[1].message
    steps = gw.job_steps(HAND, lint.id)
    assert [(s.name, s.conclusion) for s in steps] == [
        ("Set up job", "success"),
        ("Check out the code", "success"),
        ("Install SwiftLint", "success"),
        ("Run SwiftLint", "failure"),
        ("Upload the SARIF report", "skipped"),
    ]
    tail = joblog.tail(gw.job_log(HAND, lint.id), 3).text
    assert tail.split("\n")[0].startswith("TandemKit/Settings/PumpSettingsView.swift:118:1: error")
    assert tail.endswith("##[error]Process completed with exit code 2.")
    # annotations land on lines the diff shows
    files = {f.path: f for f in gw.pull_files(HAND, HAND_NUMBER).files}
    for note in notes:
        if note.path != ".github":
            assert note.start_line in new_lines(files[note.path].patch)

    running = next(r for r in gw.commit_checks(HAND, head.sha).runs if r.status == "in_progress")
    assert (running.conclusion, running.completed_at) == ("", None)
    assert [s.status for s in gw.job_steps(HAND, running.id)][-2:] == ["in_progress", "queued"]
    assert gw.job_log(HAND, running.id) is not None


def test_githubs_own_annotations_in_the_hand_written_checks_name_their_line_in_the_step():
    """A ".github" annotation's line is its line's number within the step that wrote it, the
    step's "##[group]Run …" line being line 1 (pulls.joblog), as in GitHub's own logs."""
    rows = tomllib.loads(SHIPPED_PULL_FIXTURES.read_text())["checks"]
    checked = 0
    for run in (run for commit in rows for run in commit["runs"]):
        for note in run.get("annotations", []):
            if note["path"] != ".github":
                continue
            lines = run["log"].strip("\n").split("\n")
            assert lines[0].startswith("##[group]Run ")
            assert lines[note["line"] - 1] == f"##[error]{note['message']}"
            checked += 1
    assert checked == 2


def test_ranges_of_the_hand_written_pull_request(gw):
    first, second, head = gw.pull_commits(HAND, HAND_NUMBER)
    base = first.parents[0]

    def listing(a, b):
        return [
            (f.path.rsplit("/", 1)[-1], f.status, f.additions, f.deletions)
            for f in gw.compare_files(HAND, a, b).files
        ]

    status = ("TandemPumpManager+Status.swift", "modified", 6, 0)
    settings = ("PumpSettingsView.swift", "modified", 6, 1)
    assert listing(base, first.sha) == [status, ("LastContactRow.swift", "added", 21, 0), settings]
    assert [p for p, *_ in listing(first.sha, second.sha)] == ["LastContactRow.swift"]
    assert [p for p, *_ in listing(second.sha, head.sha)] == [
        "LastContactRow.swift",
        "LastContactRowTests.swift",
    ]
    assert listing(base, second.sha) == [status, ("LastContactRow.swift", "added", 25, 0), settings]
    assert [p for p, *_ in listing(base, head.sha)] == [
        "TandemPumpManager+Status.swift",
        "LastContactRow.swift",
        "PumpSettingsView.swift",
        "LastContactRowTests.swift",
    ]
    assert gw.compare_files(HAND, base, head.sha) == gw.pull_files(HAND, HAND_NUMBER)
    assert gw.compare_files(HAND, base[:10], head.sha[:10]) == gw.pull_files(HAND, HAND_NUMBER)
    # the trailing space that matters survived, and so did the blank line of context
    settings_patch = gw.pull_files(HAND, HAND_NUMBER).files[2].patch
    assert any(
        line == "+                BatteryRow(percent: viewModel.battery) "
        for line in settings_patch.split("\n")
    )
    status_patch = gw.pull_files(HAND, HAND_NUMBER).files[0].patch
    assert " " in status_patch.split("\n") and not status_patch.endswith("\n")


# ---------------------------------------------------------------- awaiting approval


def test_a_first_time_contributors_pull_request_waits_for_approval(gw):
    repo, number = "nightscout/nocturne", 9020
    info = gw.get_pull(repo, number)
    assert info.author_association == "FIRST_TIME_CONTRIBUTOR" and info.head_repo != repo
    for commit in gw.pull_commits(repo, number):
        checks = gw.commit_checks(repo, commit.sha)
        assert checks.runs == () and checks.statuses == ()
    head = gw.commit_checks(repo, info.head_sha)
    assert head.awaiting_approval == 2
    assert head.approval_url.startswith("https://github.com/")
    assert gw.commit_checks(repo, gw.pull_commits(repo, number)[0].sha).awaiting_approval in (0, 2)
    facts = gw.row_facts(repo).facts[number]
    assert (facts.checks, facts.failed, facts.running, facts.passed) == ("", 0, 0, 0)


def test_row_facts_name_who_reviewed_or_commented_other_than_the_author(gw):
    info = gw.get_pull(HAND, HAND_NUMBER)
    people = gw.row_facts(HAND).facts[HAND_NUMBER].people
    took_part = {
        event.actor
        for event in gw.pull_timeline(HAND, HAND_NUMBER).events
        if event.kind in ("comment", "review") and not event.actor_is_bot and event.actor
    } - {info.author_login}
    assert took_part and {p.login for p in people} == took_part
    stances = [p.stance for p in people]
    assert stances == sorted(stances, key=lambda stance: stance == "commented")


# ---------------------------------------------------------------- failures


def calls(gw):
    sha = gw.pull_commits(HAND, HAND_NUMBER)[-1].sha
    return {
        "get_pull_detail": lambda: gw.get_pull_detail(HAND, HAND_NUMBER),
        "pull_timeline": lambda: gw.pull_timeline(HAND, HAND_NUMBER),
        "pull_commits": lambda: gw.pull_commits(HAND, HAND_NUMBER),
        "pull_files": lambda: gw.pull_files(HAND, HAND_NUMBER),
        "commit_diff": lambda: gw.commit_diff(HAND, sha),
        "compare_files": lambda: gw.compare_files(HAND, sha, sha),
        "review_threads": lambda: gw.review_threads(HAND, HAND_NUMBER),
        "commit_checks": lambda: gw.commit_checks(HAND, sha),
        "check_annotations": lambda: gw.check_annotations(HAND, 73000000101),
        "job_steps": lambda: gw.job_steps(HAND, 73000000101),
        "job_log": lambda: gw.job_log(HAND, 73000000101),
        "row_facts": lambda: gw.row_facts(HAND),
        "fetch_media": lambda: gw.fetch_media(IMAGE),
    }


def test_every_read_works_before_and_fails_during_an_outage():
    gateway = build()
    for name, call in calls(gateway).items():
        call()
        simulate_outage(True)
        try:
            with pytest.raises(GitHubUnavailable):
                call()
        finally:
            simulate_outage(False)
        assert name


def test_a_private_repository_the_app_is_not_installed_on_is_not_found(gw):
    hidden = "example-dev/private-kit"
    sha = "a" * 40
    for call in (
        lambda: gw.get_pull_detail(hidden, 1),
        lambda: gw.pull_timeline(hidden, 1),
        lambda: gw.pull_commits(hidden, 1),
        lambda: gw.pull_files(hidden, 1),
        lambda: gw.commit_diff(hidden, sha),
        lambda: gw.compare_files(hidden, sha, sha),
        lambda: gw.review_threads(hidden, 1),
        lambda: gw.commit_checks(hidden, sha),
        lambda: gw.check_annotations(hidden, 1),
        lambda: gw.job_steps(hidden, 1),
        lambda: gw.job_log(hidden, 1),
        lambda: gw.row_facts(hidden),
    ):
        with pytest.raises(NotFound):
            call()


def test_unknown_things_are_not_found(gw):
    sha = gw.pull_commits(HAND, HAND_NUMBER)[-1].sha
    for call in (
        lambda: gw.get_pull_detail(HAND, 1),
        lambda: gw.pull_commits("nobody/nothing", 1),
        lambda: gw.commit_diff(HAND, "f" * 40),
        lambda: gw.commit_diff(HAND, sha[:5]),  # too short to mean one commit
        lambda: gw.commit_checks(HAND, "f" * 40),
        lambda: gw.compare_files(HAND, "f" * 40, sha),
        lambda: gw.compare_files(HAND, sha, "f" * 40),
        lambda: gw.check_annotations(HAND, 1),
        lambda: gw.job_steps(HAND, 1),
        lambda: gw.job_log(HAND, 1),
    ):
        with pytest.raises(NotFound):
            call()


def test_a_check_is_found_only_in_its_own_repository(gw):
    with pytest.raises(NotFound):
        gw.check_annotations("nightscout/Trio", 73000000101)  # a check of a pull request elsewhere


# ---------------------------------------------------------------- images and videos


def read(media) -> bytes:
    try:
        return b"".join(media.chunks)
    finally:
        media.close()


def test_a_picture_is_served_whole(gw):
    media = gw.fetch_media(IMAGE)
    data = read(media)
    assert (media.status, media.content_type, media.content_range) == (200, "image/png", "")
    assert media.length == len(data) and data.startswith(b"\x89PNG\r\n\x1a\n")
    assert media.content_type in MEDIA_TYPES
    assert gw.fetch_media(IMAGE.split("?")[0]).length == len(data)  # the token is ignored


def test_a_video_is_served_in_ranges(gw):
    whole = read(gw.fetch_media(VIDEO))
    assert len(whole) < 300_000 and b"ftyp" in whole[:16]
    size = len(whole)
    cases = {
        "bytes=0-99": (0, 99),
        "bytes=100-": (100, size - 1),
        "bytes=-50": (size - 50, size - 1),
        f"bytes=10-{size + 500}": (10, size - 1),
    }
    for header, (start, end) in cases.items():
        media = gw.fetch_media(VIDEO, header)
        data = read(media)
        assert (media.status, media.content_type) == (206, "video/mp4")
        assert media.content_range == f"bytes {start}-{end}/{size}"
        assert media.length == len(data) == end - start + 1
        assert data == whole[start : end + 1]
    # a header that means nothing is ignored, and the whole video comes back
    assert gw.fetch_media(VIDEO, "items=1-2").status == 200
    assert gw.fetch_media(VIDEO, "bytes=0-1,5-6").status == 200


def test_the_attachment_address_of_the_video_serves_it_too(gw):
    url = "https://github.com/user-attachments/assets/a3f94d17-6c08-4e5b-8d21-b70c5e9a1f34"
    assert read(gw.fetch_media(url)) == read(gw.fetch_media(VIDEO))


def test_a_range_outside_the_file_and_other_urls_are_not_found(gw):
    size = len(read(gw.fetch_media(VIDEO)))
    for header in (f"bytes={size}-", "bytes=-0", "bytes=9-3"):
        with pytest.raises(NotFound):
            gw.fetch_media(VIDEO, header)
    for url in (
        "https://private-user-images.githubusercontent.com/1/2-nothing.png",  # allowed, unknown
        "https://example.org/4100001/392150001-5e8b1c7a-2d94-4f60-b3a1-9c7d0e4f6a82.png",
        IMAGE.replace("https:", "http:"),
        "file:///etc/passwd",
        "",
    ):
        with pytest.raises(NotFound):
            gw.fetch_media(url)


# ---------------------------------------------------------------- the small builder


def test_a_plain_description_becomes_escaped_paragraphs():
    html = body_to_html("First <b>line</b> & more\nsecond line\n\nUse `a < b` here.\n")
    assert html == (
        '<p dir="auto">First &lt;b&gt;line&lt;/b&gt; &amp; more<br>\nsecond line</p>\n'
        '<p dir="auto">Use <code>a &lt; b</code> here.</p>'
    )
    assert body_to_html("") == ""
