"""A commit's checks as the pages say them: outcomes, order, counts and words."""

from datetime import UTC, datetime, timedelta

from github.gateway import CheckRun, CommitChecks, StatusContext, Step
from pulls import checks
from pulls.checks import FAILED, PASSED, RUNNING, SKIPPED, failed_step, safe_link, summarise, took

T0 = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def run(id, name, status="completed", conclusion="success", workflow="ci", seconds=60, url=""):
    done = status == "completed"
    return CheckRun(
        id=id,
        name=name,
        workflow=workflow,
        status=status,
        conclusion=conclusion if done else "",
        started_at=T0,
        completed_at=T0 + timedelta(seconds=seconds) if done else None,
        html_url=url,
        is_actions=True,
        annotation_count=0,
    )


def status(context, state="success", url=""):
    return StatusContext(context, state, "", url, T0)


def test_a_check_runs_outcome_in_one_of_four_words():
    cases = {
        ("completed", "success"): PASSED,
        ("completed", "failure"): FAILED,
        ("completed", "timed_out"): FAILED,
        ("completed", "cancelled"): FAILED,
        ("completed", "startup_failure"): FAILED,
        ("completed", "action_required"): FAILED,
        ("completed", "stale"): FAILED,
        ("completed", "neutral"): SKIPPED,
        ("completed", "skipped"): SKIPPED,
        ("in_progress", ""): RUNNING,
        ("queued", ""): RUNNING,
        ("waiting", ""): RUNNING,
    }
    for (state, conclusion), expected in cases.items():
        assert checks.run_outcome(run(1, "x", state, conclusion)) == expected, (state, conclusion)


def test_a_commit_statuss_outcome():
    assert checks.status_outcome(status("a", "pending")) == RUNNING
    assert checks.status_outcome(status("a", "failure")) == FAILED
    assert checks.status_outcome(status("a", "error")) == FAILED
    assert checks.status_outcome(status("a", "success")) == PASSED


def test_failed_first_then_running_then_passed_then_skipped_each_by_name():
    summary = summarise(
        CommitChecks(
            "abc",
            runs=(
                run(1, "zeta", conclusion="skipped"),
                run(2, "beta"),
                run(3, "alpha"),
                run(4, "build", status="in_progress"),
                run(5, "lint", conclusion="failure"),
                run(6, "Aardvark", conclusion="failure", workflow="ci"),
            ),
            statuses=(status("DCO"), status("legacy", "failure")),
        )
    )
    # within an outcome by workflow (a status has none, so it comes first), then by name
    assert [item.name for item in summary.items] == [
        "legacy",
        "Aardvark",
        "lint",
        "build",
        "DCO",
        "alpha",
        "beta",
        "zeta",
    ]


def test_counts_and_the_label_beside_the_commits_glyph():
    def summary(*runs, statuses=()):
        return summarise(CommitChecks("abc", runs=tuple(runs), statuses=statuses))

    mixed = summary(
        run(1, "a", conclusion="failure"),
        run(2, "b", conclusion="failure"),
        run(3, "c", status="queued"),
        run(4, "d"),
        run(5, "e", conclusion="neutral"),
    )
    # skipped on their own, as GitHub's summary has them ("2 failing, 1 skipped, 1 successful")
    assert (mixed.failed, mixed.running, mixed.passed, mixed.skipped) == (2, 1, 1, 1)
    assert (mixed.state, mixed.label) == ("failure", "2 failed")
    running = summary(run(1, "a", status="in_progress"), run(2, "b"))
    assert (running.state, running.label) == ("running", "1 running")
    passed = summary(run(1, "a"), statuses=(status("s"),))
    assert (passed.state, passed.label) == ("success", "Checks passed")
    nothing = summary()
    assert (nothing.state, nothing.label) == ("", "") and nothing.items == ()


def test_an_item_has_a_key_a_glyph_a_word_and_a_full_name():
    summary = summarise(
        CommitChecks(
            "abc",
            runs=(run(7, "unit tests", conclusion="failure", workflow="test", seconds=72),),
            statuses=(status("DCO"),),
        )
    )
    failed = summary.find("run-7")
    assert (failed.glyph, failed.word, failed.took) == ("failure", "Failed", "1m 12s")
    assert failed.full_name == "test / unit tests"
    dco = summary.find("status-DCO")
    assert dco.full_name == "DCO" and dco.word == "Passed" and dco.took == ""
    assert summary.find("run-99") is None


def test_the_approval_a_commit_waits_for_is_carried_along():
    summary = summarise(CommitChecks("abc", (), (), awaiting_approval=2, approval_url="https://x"))
    assert (summary.awaiting_approval, summary.approval_url) == (2, "https://x")


def test_a_link_is_a_web_address_or_nothing():
    assert safe_link("https://example.org/a") == "https://example.org/a"
    assert safe_link("  http://example.org/a ") == "http://example.org/a"
    for bad in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "/relative", ""):
        assert safe_link(bad) == "", bad
    # whatever a service put in a status reaches the page only as a safe link
    summary = summarise(CommitChecks("abc", (), (status("evil", url="javascript:alert(1)"),)))
    assert summary.find("status-evil").github_url == ""


def test_how_long_something_took():
    assert took(None, T0) == ""
    assert took(T0, T0 + timedelta(seconds=48)) == "48s"
    assert took(T0, T0 + timedelta(seconds=72)) == "1m 12s"
    assert took(T0, T0 + timedelta(minutes=59, seconds=59)) == "59m 59s"
    assert took(T0, T0 + timedelta(hours=1, minutes=8)) == "1h 08m"
    assert took(T0, T0 - timedelta(seconds=5)) == "0s"  # never negative


def test_a_running_check_has_taken_until_now(clock):
    clock.current = T0 + timedelta(seconds=125)
    assert took(T0, None) == "2m 05s"


def test_the_step_a_job_failed_at():
    def step(n, name, conclusion):
        return Step(n, name, "completed", conclusion, T0, T0)

    steps = [
        step(1, "Set up", "success"),
        step(2, "Run tests", "failure"),
        step(3, "Post", "skipped"),
    ]
    assert failed_step(steps).name == "Run tests"
    assert failed_step([step(1, "Set up", "success")]) is None
    assert failed_step([]) is None and failed_step(None) is None
