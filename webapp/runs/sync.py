"""Following a run: asking its driver where it has got to, and keeping the answer on its row.

No webhook. A thread in each web worker calls `follow` for every active run every
RUN_BACKGROUND_SYNC_SECONDS (runs.background), so the saved state of a run nobody is looking at
still moves. A page that shows a run (or a list of runs), the API and the MCP tools call `follow`
(or `follow_active`) too, which asks the driver only when the saved answer is older than the
read's limit, saves what the driver says, and, the first time it sees the run completed, collects
its result (results.py).

A driver that cannot be reached (GitHub down, a bad answer) leaves the saved state as it was; the
page says "Could not check just now". A run is never failed or started again because of that, and
a run GitHub has not shown yet (`driver_state["match_overdue"]`) stays queued with a warning.
A run that is still "starting" after RUN_START_TIMEOUT_SECONDS becomes "could not start"
(stale.py).
"""

import dataclasses
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from osaid_review import caching, timing

from . import results, stale
from .execution import driver_for
from .models import IN_PROGRESS, QUEUED, TestRun

logger = logging.getLogger(__name__)

# The states a driver is asked about. A run that is still "starting" has not been handed to its
# driver (the request is being sent, or the process stopped before it was), so there is nothing
# to ask.
FOLLOWED = (QUEUED, IN_PROGRESS)

# What a check may change. Asking GitHub takes a while, and what else was saved meanwhile (that the
# bot's comment is posted, a cancel) stays as it is
SYNCED = (
    "state",
    "conclusion",
    "steps",
    "started_at",
    "completed_at",
    "external_id",
    "external_url",
    "synced_at",
    "driver_state",
)

# How long a failed check is not repeated, so a page that is polled while GitHub is down does not
# ask again on every request
FAILED_CHECK_SECONDS = 10


def now() -> datetime:
    """The clock the limits go by (a function so tests can move it)."""
    return timezone.now()


def _step_row(step) -> dict:
    """A step as it is kept on the row: JSON, with a start time only where one is known."""
    row = dataclasses.asdict(step)
    began = row.pop("started_at", None)
    if began is not None:
        row["started_at"] = began.isoformat()
    return row


def apply_status(run: TestRun, status) -> None:
    run.state = status.state
    run.conclusion = status.conclusion or ""
    if status.steps is not None:
        run.steps = [_step_row(step) for step in status.steps]
    started = getattr(status, "started_at", None)
    completed = getattr(status, "completed_at", None)
    if status.state == QUEUED or getattr(status, "not_started", False):
        run.started_at = None  # an earlier attempt's, or saved while it was still waiting
    elif started is not None:
        run.started_at = started
    if completed is not None:
        run.completed_at = completed
    # A driver that learned the run's identity after `start` hands it over here
    if getattr(status, "external_id", None):
        run.external_id = status.external_id
    if getattr(status, "external_url", None):
        run.external_url = status.external_url
    run.synced_at = now()


def _failed_key(run: TestRun) -> str:
    return f"run-check-failed-{run.pk}"


def check_failed(run: TestRun) -> bool:
    """Whether the last check of this run's driver failed (and has not succeeded since)."""
    return bool(caching.get(_failed_key(run)))


@timing.timed("run_sync")
def sync_run(run: TestRun) -> TestRun:
    """Read the run's state from its driver and save it, whatever its age; then collect its
    result if it has just completed. The driver may change `driver_state`, which is saved with
    the rest. Errors from the driver propagate."""
    status = driver_for(run).sync(run)
    apply_status(run, status)
    run.save(update_fields=SYNCED)
    caching.delete(_failed_key(run))
    results.collect_if_due(run)
    return run


def is_stale(run: TestRun, seconds: int) -> bool:
    return run.synced_at is None or now() - run.synced_at >= timedelta(seconds=seconds)


def follow(run: TestRun, max_age: int | None = None) -> bool:
    """Bring a run up to date if what is saved is older than `max_age` seconds (the run page's
    limit by default). Returns False only when the driver was asked and could not answer."""
    limit = settings.RUN_SYNC_SECONDS if max_age is None else max_age
    stale.expire(run)  # a run that never got past "starting" is given up on
    if run.state in FOLLOWED and is_stale(run, limit):
        if check_failed(run):
            return False
        try:
            sync_run(run)
        except Exception:
            # A message from a driver may hold anything: log it, tell the person plainly
            logger.exception("Could not check run %s", run.pk)
            caching.set(_failed_key(run), True, FAILED_CHECK_SECONDS)
            run.save(update_fields=["driver_state"])
            return False
        return True
    results.collect_if_due(run)  # a run seen completed whose result was never collected
    return True


def follow_active(runs, request=None, max_age: int | None = None) -> None:
    """For a list page: check the active runs among `runs` whose saved answer is older than the
    list limit, oldest answer first. A request checks at most RUN_LIST_SYNC_MAX runs in all,
    however many lists it draws (the count is kept on the request)."""
    limit = settings.RUN_LIST_SYNC_SECONDS if max_age is None else max_age
    for run in runs:
        stale.expire(run)
    left = getattr(request, "run_syncs_left", settings.RUN_LIST_SYNC_MAX)
    due = [r for r in runs if r.state in FOLLOWED and is_stale(r, limit)]
    due.sort(key=lambda r: (r.synced_at is not None, r.synced_at or r.created_at))
    for run in due[: max(0, left)]:
        follow(run, limit)
        left -= 1
    if request is not None:
        request.run_syncs_left = left
