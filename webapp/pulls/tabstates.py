"""The glyph each of the pull request's right-hand tabs shows: CI checks, Agentic review and
Agentic tests, in the stylesheet's ci-* classes (the CI glyphs the pages already use):

    success  ✓  green   finished and passed (checks passed; a review with no important finding;
                        a test whose verdict is "works as expected")
    failure  ✕  red     failed (a check failed; a review or a test that could not finish; a test
                        whose verdict is "not working as expected")
    waiting  !  amber   finished, but needs a person's eye (a review with important findings; a
                        test that was only partly verified, was inconclusive or finished without a
                        verdict)
    running  ◐  blue    under way
    queued   ◌  grey    asked for, not started yet
    skipped  -  grey    cancelled
    none     ⓘ  grey    none has run yet for this commit (checks, review) or pull request (tests)
"""

from dataclasses import dataclass

SUCCESS, FAILURE, WAITING, RUNNING, QUEUED, SKIPPED, NONE = (
    "success",
    "failure",
    "waiting",
    "running",
    "queued",
    "skipped",
    "none",
)


@dataclass(frozen=True)
class TabState:
    glyph: str  # a ci-* class
    word: str  # for screen readers and the tooltip


def checks_state(summary) -> TabState:
    if summary is None:
        return TabState(NONE, "CI checks could not be read")
    if not summary.items:
        return TabState(NONE, "No CI checks on this commit")
    return TabState(summary.state, summary.label)


def review_state(review) -> TabState:
    if review is None or review.status == "skipped":
        return TabState(NONE, "Not reviewed yet")
    if review.status == "queued":
        return TabState(QUEUED, "Review queued")
    if review.status == "running":
        return TabState(RUNNING, "Review running")
    if review.status == "failed":
        return TabState(FAILURE, "The review failed")
    if review.important:
        count = review.important
        return TabState(WAITING, f"{count} important finding{'s' if count != 1 else ''}")
    return TabState(SUCCESS, "Reviewed: no important findings")


def tests_state(run) -> TabState:
    """From the newest test of the pull request."""
    if run is None:
        return TabState(NONE, "Not tested yet")
    if run.state in ("starting", "queued"):
        return TabState(QUEUED, run.state_label)
    if run.state == "in_progress":
        return TabState(RUNNING, run.state_label)
    if run.state == "start_failed":
        return TabState(FAILURE, run.state_label)
    if run.shows_verdict:
        glyph = {"works": SUCCESS, "broken": FAILURE}.get(run.verdict, WAITING)
        return TabState(glyph, f"Latest test: {run.verdict_line}")
    if run.conclusion == "cancelled":
        return TabState(SKIPPED, "Latest test cancelled")
    if run.conclusion in ("failure", "timed_out"):
        return TabState(FAILURE, "Latest test failed")
    return TabState(WAITING, "Latest test finished without a verdict")


def states(pr, summary) -> dict:
    """{"checks", "review", "testing"}: each tab's TabState, and "agentic_review": the head
    commit's review (or None), for the rail."""
    from accounts import repo_access
    from reviews.models import AgenticReview
    from runs.models import TestRun

    viewer = repo_access.current()
    reviews = AgenticReview.objects.filter(pull=pr, head_sha=pr.head_sha)
    review = viewer.visible(reviews, project="project_key").first() if pr.pk else None
    runs = TestRun.objects.filter(pull_id=pr.pk).order_by("-created_at", "-id")
    run = viewer.visible(runs, project="project_key", strategy="strategy_key")
    run = run.first() if pr.pk else None
    return {
        "checks": checks_state(summary),
        "review": review_state(review),
        "testing": tests_state(run),
        "agentic_review": review,
    }
