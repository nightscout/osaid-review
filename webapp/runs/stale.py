"""A run that stayed "starting": the process that was sending the request died before it could
say whether GitHub accepted it. Nothing else would ever move such a run, and it would count as
active for good (a run on this computer would keep it busy), so after START_TIMEOUT_SECONDS
(RUN_START_TIMEOUT_SECONDS in the settings) it becomes "could not start". The text does not
claim that nothing ran: the request may have gone through, so it sends the person to the
strategy's own page.

Held demo runs (driver_state["hold"]) are left as they are.
"""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import START_FAILED, START_UNFINISHED, STARTING, TestRun

START_TIMEOUT_SECONDS = 600


def timeout() -> timedelta:
    return timedelta(
        seconds=int(getattr(settings, "RUN_START_TIMEOUT_SECONDS", START_TIMEOUT_SECONDS))
    )


def is_stale(run: TestRun) -> bool:
    return (
        run.state == STARTING
        and not run.driver_state.get("hold")
        and timezone.now() - run.created_at > timeout()
    )


def expire(run: TestRun) -> bool:
    """Turn `run` into "could not start" if it has been starting too long. Returns whether it did.
    Only a row that is still starting is changed, so a run that moved on in the meantime is
    left alone (and `run` is brought up to date)."""
    if not is_stale(run):
        return False
    changed = TestRun.objects.filter(pk=run.pk, state=STARTING).update(
        state=START_FAILED, failure_reason=START_UNFINISHED
    )
    if changed:
        run.state, run.failure_reason = START_FAILED, START_UNFINISHED
    else:
        run.refresh_from_db()
    return bool(changed)


def expire_all() -> int:
    """The same for every run that has been starting too long."""
    old = TestRun.objects.filter(state=STARTING, created_at__lt=timezone.now() - timeout())
    return sum(expire(run) for run in old)
