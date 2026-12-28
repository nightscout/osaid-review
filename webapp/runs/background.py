"""The active test runs, kept up to date by a thread in each web worker, so a run's state in the
database (and so in the API and the MCP tools, which read only the database) never lags its
driver by much more than RUN_BACKGROUND_SYNC_SECONDS (30 seconds).

gunicorn's post_worker_init starts the thread (deploy/gunicorn.conf.py), as it does the pull
request sync (pulls.background). Every interval it asks the driver of each queued or in-progress
run whose saved answer is older than the interval (runs.sync.follow, oldest answer first), gives
up on a run that never got past "starting" (stale.py), and collects the result of a run seen
completed whose result was never collected (results.py). A run a
page has just checked is not asked again, and a driver that cannot be reached is not asked again
for a few seconds (sync.FAILED_CHECK_SECONDS): the saved state is left as it was, as on a page.

A pass also starts again the autofills and agentic reviews that a deploy or a crash interrupted
(tasks.runner.sweep), and posts the bot's comments on what has ended (publicruns.autocomment).

Every worker of every container instance has a thread, and one pass at a time is enough: a pass
takes a lease (a row in the database) and the others skip while it holds it, and a pass is
skipped too when another one finished less than an interval ago (less a few seconds' slack).

Where no thread runs (runserver, the tests, a management command) the pages, the API and the MCP
tools still ask the driver about what they show when it is stale (sync.follow and
sync.follow_active), as the pages always have.
"""

import logging
import os
import socket
import threading
import time
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import connections
from django.utils import timezone

from housekeeping.models import Fact
from osaid_review import timing
from publicruns import autocomment
from tasks import runner as tasks

from . import results, stale, sync
from .models import COMPLETED, TestRun

logger = logging.getLogger(__name__)

RUNNING = "runs_sync:running_until"  # the lease: held until checked_at, by `value`
DONE = "runs_sync:done_at"  # when the last pass finished (checked_at)
LEASE_SECONDS = 5 * 60  # a pass that died holding the lease frees it after this
# A pass counts another that finished this much less than an interval ago as fresh, and a run
# checked this much less than an interval ago as up to date, so workers whose clocks tick a little
# apart do not each make a pass
SLACK_SECONDS = 5
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)

_thread: threading.Thread | None = None
_thread_pid: int | None = None
_lock = threading.Lock()


def _holder() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def interval() -> int:
    return int(settings.RUN_BACKGROUND_SYNC_SECONDS)


def fresh_for() -> int:
    """How old a pass, or a run's saved answer, may be and still count as up to date."""
    return max(interval() - SLACK_SECONDS, 0)


def running() -> bool:
    """Whether this process keeps the active runs up to date itself."""
    return _thread is not None and _thread_pid == os.getpid() and _thread.is_alive()


def start(seconds: float | None = None) -> bool:
    """Start this process's thread (once per process). False if it is already running or
    switched off (RUN_BACKGROUND_SYNC)."""
    global _thread, _thread_pid
    if not settings.RUN_BACKGROUND_SYNC:
        return False
    with _lock:
        if running():
            return False
        every = float(seconds if seconds is not None else interval())
        _thread = threading.Thread(
            target=_run_forever, args=(every,), name="runs-sync", daemon=True
        )
        _thread_pid = os.getpid()
        _thread.start()
    logger.info("active run sync every %.0f s in this worker", every)
    return True


def _run_forever(every: float) -> None:
    while True:
        try:
            run_once()
        except Exception:  # never let the thread die: the next interval tries again
            logger.exception("active run sync crashed")
        finally:
            connections.close_all()  # this thread's connection back to the pool until next time
        time.sleep(every)


# ---------------------------------------------------------------- one pass


def _fact(name: str) -> None:
    # (get_or_create itself answers a row made meanwhile by another worker)
    Fact.objects.get_or_create(name=name, defaults={"value": "", "checked_at": EPOCH})


def _acquire(now: datetime) -> bool:
    _fact(RUNNING)
    taken = Fact.objects.filter(name=RUNNING, checked_at__lt=now).update(
        checked_at=now + timedelta(seconds=LEASE_SECONDS), value=_holder()
    )
    return taken == 1


def _release() -> None:
    Fact.objects.filter(name=RUNNING, value=_holder()).update(checked_at=EPOCH, value="")


def _recently_done(now: datetime) -> bool:
    since = now - timedelta(seconds=fresh_for())
    return Fact.objects.filter(name=DONE, checked_at__gt=since).exists()


def due() -> list[TestRun]:
    """The runs a pass looks at: the queued and in-progress ones, oldest saved answer first, then
    the completed ones whose result is still to be collected."""
    active = list(TestRun.objects.filter(state__in=sync.FOLLOWED))
    active.sort(key=lambda r: (r.synced_at is not None, r.synced_at or r.created_at))
    uncollected = TestRun.objects.filter(
        state=COMPLETED, conclusion="success", results_state=results.PENDING
    )
    return active + list(uncollected)


def run_once(force: bool = False) -> str:
    """One pass, unless another worker is under way, or (unless `force`) one finished less than
    an interval ago. Returns what happened: "synced", "failed", "busy" or "fresh"."""
    now = timezone.now()
    if not force and _recently_done(now):
        return "fresh"
    if not _acquire(now):
        return "busy"
    return _pass()


@timing.timed("runs_sync")
def _pass() -> str:
    """Follow every run that is due, holding the lease; release it however it ends."""
    outcome, checked, failed = "failed", 0, 0
    with timing.work("runs_sync") as stats:
        try:
            tasks.sweep_safely()
            stale.expire_all()  # a run that never got past "starting" is given up on
            limit = fresh_for()
            for run in due():
                asked = run.state in sync.FOLLOWED and sync.is_stale(run, limit)
                if not sync.follow(run, limit):
                    failed += 1
                elif asked:
                    checked += 1
            autocomment.catch_up()
            _fact(DONE)
            Fact.objects.filter(name=DONE).update(checked_at=timezone.now(), value=_holder())
            outcome = "synced"
        finally:
            _release()
            stats.note(outcome=outcome, checked=checked, unreachable=failed)
            if not checked and not failed:
                stats.level = logging.DEBUG  # nothing was running: every 30 seconds
    return outcome
