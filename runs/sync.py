"""Asking a run's driver where it has got to, and keeping the answer on the run's row.

Milestone 5 needs only the plain case: one call, one save. Following a run (polling, collecting
the result when it finishes) builds on `sync_run`.
"""

import dataclasses

from django.utils import timezone

from .execution import driver_for
from .models import TestRun


def apply_status(run: TestRun, status) -> None:
    run.state = status.state
    run.conclusion = status.conclusion or ""
    if status.steps is not None:
        run.steps = [dataclasses.asdict(step) for step in status.steps]
    started = getattr(status, "started_at", None)
    completed = getattr(status, "completed_at", None)
    if started is not None:
        run.started_at = started
    if completed is not None:
        run.completed_at = completed
    # A driver that learned the run's identity after `start` hands it over here
    if getattr(status, "external_id", None):
        run.external_id = status.external_id
    if getattr(status, "external_url", None):
        run.external_url = status.external_url
    run.synced_at = timezone.now()


def sync_run(run: TestRun) -> TestRun:
    """Read the run's state from its driver and save it. The driver may change `driver_state`,
    which is saved with the rest."""
    status = driver_for(run).sync(run)
    apply_status(run, status)
    run.save()
    return run
