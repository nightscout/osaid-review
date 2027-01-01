"""Collecting a finished run's result: once, in the request that notices it.

When a run is seen completed (and succeeded), the strategy's result adapter reads what the run
left behind, through the executing driver's artifact source, and the normalized result is kept on
the run's row; the report is saved through the storage API at `reports/<run id>/report.html`.
Nothing here is public: the report is only ever read back by the app's own view.

`results_state` says how it went: stored, missing (nothing was collected and something was
absent, as when the files have expired at the source), too_large (a report or file over the size
limit), or failed (collecting raised). A run that did not succeed leaves `pending` alone: there
is no result to collect, and its page shows what stopped it.
"""

import logging
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction

from adapters import get_adapter
from adapters.base import Problem, Result, sha_matches
from github import GitHubUnavailable, NotFound
from osaid_review import timing

from .execution import driver_for
from .models import COMPLETED, TestRun

logger = logging.getLogger(__name__)

PENDING = "pending"


def report_name(run_id: int) -> str:
    return f"reports/{run_id}/report.html"


def is_due(run: TestRun) -> bool:
    """Whether the run has finished successfully and its result has not been collected."""
    return run.state == COMPLETED and run.conclusion == "success" and run.results_state == PENDING


def state_of(result: Result) -> str:
    kinds = {problem.kind for problem in result.problems}
    if "too_large" in kinds:
        return "too_large"
    nothing = (
        result.verdict is None
        and not result.summary
        and not result.report
        and not result.comment
        and not result.tested
    )
    if nothing and "missing" in kinds:
        return "missing"
    return "stored"


def _store(run: TestRun, result: Result) -> None:
    run.verdict = result.verdict or ""
    run.gap = result.gap
    run.summary = result.summary or ""
    run.comment = result.comment or ""
    run.tested = [dict(entry) for entry in result.tested]
    run.results_state = state_of(result)
    if result.report:
        name = report_name(run.pk)
        if default_storage.exists(name):
            default_storage.delete(name)
        run.report_key = default_storage.save(name, ContentFile(result.report))
    else:
        run.report_key = ""


@timing.timed("run_result")
def collect(run: TestRun, source=None) -> bool:
    """Collect the run's result unless that has been done. Returns whether it ran now. `source`
    stands in for the driver's artifact source (the demo data uses it to show a result whose
    files are gone, or too large).

    The row is locked for the duration (a no-op on SQLite), so two requests that notice the same
    completion collect once. A source that cannot be reached right now (GitHub down) leaves the
    run pending, to be tried again the next time it is opened. Anything else that goes wrong
    marks the result `failed`."""
    with transaction.atomic():
        locked = TestRun.objects.select_for_update().get(pk=run.pk)
        if not is_due(locked):
            _copy(run, locked)
            return False
        try:
            adapter = get_adapter(locked.strategy_snapshot["result"])
            source = source if source is not None else driver_for(locked).artifacts(locked)
            result = adapter.collect(source, locked)
        except NotFound:
            # The run, or its files, are gone from the source (they expire there)
            result = Result(problems=(Problem("missing", "The run's files are no longer there."),))
        except GitHubUnavailable:
            logger.warning("Could not reach the source of run %s's result; will try again", run.pk)
            _copy(run, locked)
            return False
        except Exception:
            logger.exception("Could not collect the result of run %s", run.pk)
            locked.results_state = "failed"
            locked.save(update_fields=["results_state"])
            _copy(run, locked)
            return True
        _store(locked, result)
        locked.save(
            update_fields=[
                "verdict",
                "gap",
                "summary",
                "comment",
                "tested",
                "results_state",
                "report_key",
            ]
        )
        _copy(run, locked)
        return True


def _copy(run: TestRun, saved: TestRun) -> None:
    """Make the caller's object show what the row now holds."""
    for name in (
        "verdict",
        "gap",
        "summary",
        "comment",
        "tested",
        "results_state",
        "report_key",
        "state",
        "conclusion",
    ):
        setattr(run, name, getattr(saved, name))


def collect_if_due(run: TestRun) -> bool:
    return collect(run) if is_due(run) else False


# ---------------------------------------------------------------- the tested commit


@dataclass(frozen=True)
class TestedCommit:
    """What the run says it tested of the pull request's own repository, against the commit the
    pull request was at when the test was started."""

    __test__ = False  # not a pytest class

    tested: str  # as recorded: full, or abbreviated by a strategy that records it so
    requested: str  # full
    same: bool


def tested_commit(run: TestRun) -> TestedCommit | None:
    """The tested commit of the run's own repository, or None when the result does not name
    one. Shas may be abbreviated (7 or more digits), so they are compared as prefixes."""
    for entry in run.tested or ():
        if not isinstance(entry, dict) or str(entry.get("repo", "")).lower() != run.repo.lower():
            continue
        sha = str(entry.get("sha", ""))
        if sha:
            return TestedCommit(
                sha, run.head_sha_at_request, sha_matches(sha, run.head_sha_at_request)
            )
    return None
