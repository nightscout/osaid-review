"""The projects' open pull requests, kept fresh by a thread in each web worker, so a page reads
them from the database and never waits for GitHub.

gunicorn's post_worker_init starts the thread (deploy/gunicorn.conf.py). It syncs at once, then
every PULLS_SYNC_SECONDS (5 minutes), and as soon as someone signs in (`wake`, from the
user_logged_in signal). A sync is pulls.sync.refresh over every repository of every project: a
repository's list is read with its ETag, so one that has not changed is a free 304, and its
facts (checks, reviews, sizes) are read again only when the list changed or they are
PULLS_FACTS_SECONDS old. The reads go through pulls.sync's pool, and GitHub never sees more than
github.client.MAX_IN_FLIGHT requests at once from the process.

Every worker of every container instance has a thread, and one sync at a time is enough: a run
takes a lease (a row in the database) and the others skip while it holds it. A scheduled run is
also skipped when another one finished less than an interval ago; the run at start and the one
after a sign-in sync whatever the last one's age, unless one is under way.

The scheduled runs stay with one worker: the one that finished the last sync. Each worker has its
own installation tokens (github.apps), and GitHub answers "not modified" only to the token an
ETag was given to, so a list another worker read last comes back whole. The other workers stand
by, and one of them takes over when the last sync is STANDBY_SECONDS more than an interval old
(its worker is gone, or stuck); a worker that syncs at start or after a sign-in has the scheduled
runs from then on.

Where no thread runs (runserver, the tests, a management command) a page still reads what is
stale itself (pulls.views), as it always has.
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

from github import get_gateway
from housekeeping.models import Fact
from osaid_review import metrics, timing
from registry import get_registry

from . import discovery, sync

logger = logging.getLogger(__name__)

RUNNING = "pulls_sync:running_until"  # the lease: held until checked_at, by `value`
DONE = "pulls_sync:done_at"  # when the last sync finished (checked_at)
LEASE_SECONDS = 6 * 60  # a sync that died holding the lease frees it after this
SLACK_SECONDS = 30  # a scheduled run counts a sync this much younger than an interval as fresh
STANDBY_SECONDS = 60  # another worker's sync is left this much longer than an interval
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)

_wake = threading.Event()
_thread: threading.Thread | None = None
_thread_pid: int | None = None
_lock = threading.Lock()


def _holder() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def running() -> bool:
    """Whether this process keeps the lists fresh itself (pages then never read GitHub for
    them)."""
    return _thread is not None and _thread_pid == os.getpid() and _thread.is_alive()


def wake() -> None:
    """Sync now rather than at the next interval (someone signed in). Nothing where no thread
    runs."""
    if running():
        _wake.set()


def start(interval: float | None = None) -> bool:
    """Start this process's thread (once per process). False if it is already running or
    switched off (PULLS_BACKGROUND_SYNC)."""
    global _thread, _thread_pid
    if not settings.PULLS_BACKGROUND_SYNC:
        return False
    with _lock:
        if running():
            return False
        seconds = float(interval if interval is not None else settings.PULLS_SYNC_SECONDS)
        _thread = threading.Thread(
            target=_run_forever, args=(seconds,), name="pulls-sync", daemon=True
        )
        _thread_pid = os.getpid()
        _thread.start()
    logger.info("pull request sync every %.0f s in this worker", seconds)
    return True


def _run_forever(interval: float) -> None:
    forced = True  # the run at start
    while True:
        wait = interval
        try:
            run_once(force=forced)
            wait = _next_wait(interval)
        except Exception:  # never let the thread die: the next interval tries again
            logger.exception("pull request sync crashed")
        finally:
            connections.close_all()  # this thread's connection back to the pool until next time
        woken = _wake.wait(wait)
        _wake.clear()
        forced = woken


# ---------------------------------------------------------------- one run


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


def _last_done() -> tuple[datetime, str] | None:
    """When the last sync finished, and the worker that ran it. None before the first."""
    return Fact.objects.filter(name=DONE).values_list("checked_at", "value").first()


def _takeover_seconds() -> float:
    """How old another worker's last sync gets before this one runs the scheduled sync."""
    return settings.PULLS_SYNC_SECONDS + STANDBY_SECONDS


def _skip(now: datetime) -> str | None:
    """Why a scheduled run does not sync now: "fresh" when a sync finished less than an interval
    ago, "standby" when the worker that ran the last one is still due to run the next. None
    when it should."""
    done = _last_done()
    if done is None:
        return None
    age = (now - done[0]).total_seconds()
    if age < settings.PULLS_SYNC_SECONDS - SLACK_SECONDS:
        return "fresh"
    if done[1] and done[1] != _holder() and age < _takeover_seconds():
        return "standby"
    return None


def _next_wait(interval: float) -> float:
    """How long this worker's thread sleeps: an interval, or, while another worker has the
    scheduled runs, until that worker's last sync is old enough to take over from (at least
    SLACK_SECONDS, at most an interval)."""
    done = _last_done()
    if done is None or done[1] in ("", _holder()):
        return interval
    until = _takeover_seconds() - (timezone.now() - done[0]).total_seconds()
    return min(interval, max(SLACK_SECONDS, until + 1))


def repos() -> list[str]:
    """Every repository of every project, once each (what `/` and the project pages list)."""
    names: dict[str, str] = {}
    for project in get_registry().projects:
        for entry in discovery.project_repos(project):
            names.setdefault(entry.repo.lower(), entry.repo)
    return list(names.values())


def run_once(force: bool = False) -> str:
    """One sync, unless another worker is under way, or (unless `force`) one finished less than
    an interval ago or the scheduled runs are another worker's. Returns what happened: "synced",
    "failed", "busy", "fresh" or "standby"."""
    now = timezone.now()
    if not force:
        skipped = _skip(now)
        if skipped:
            return skipped
    if not _acquire(now):
        return "busy"
    return _sync()


def _sync() -> str:
    """Sync every project's repositories, holding the lease; release it however it ends."""
    stats = timing.Stats()
    started = time.perf_counter()
    outcome, count = "failed", 0
    try:
        names = repos()
        count = len(names)
        with timing.attached(stats):
            sync.refresh(names, gateway=get_gateway())
        _fact(DONE)
        Fact.objects.filter(name=DONE).update(checked_at=timezone.now(), value=_holder())
        outcome = "synced"
        # agentic reviews that start by themselves, in the worker holding the lease (reviews.auto)
        from reviews import auto

        auto.safely()
    finally:
        seconds = time.perf_counter() - started
        _release()
        metrics.observe_background_sync(outcome, seconds)
        logger.info(
            "pull request sync %s: %d repositories in %.0f ms; db %d queries %.0f ms, "
            "%d new connections; github %d calls %.0f ms",
            outcome,
            count,
            seconds * 1000,
            stats.db_queries,
            stats.db_seconds * 1000,
            stats.db_connections,
            stats.github_calls,
            stats.github_seconds * 1000,
        )
    return outcome
