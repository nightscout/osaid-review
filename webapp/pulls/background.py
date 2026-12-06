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
        try:
            run_once(force=forced)
        except Exception:  # never let the thread die: the next interval tries again
            logger.exception("pull request sync crashed")
        finally:
            connections.close_all()  # this thread's connection back to the pool until next time
        woken = _wake.wait(interval)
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


def _recently_done(now: datetime) -> bool:
    fresh_for = timedelta(seconds=settings.PULLS_SYNC_SECONDS - SLACK_SECONDS)
    return Fact.objects.filter(name=DONE, checked_at__gt=now - fresh_for).exists()


def repos() -> list[str]:
    """Every repository of every project, once each (what `/` and the project pages list)."""
    names: dict[str, str] = {}
    for project in get_registry().projects:
        for entry in discovery.project_repos(project):
            names.setdefault(entry.repo.lower(), entry.repo)
    return list(names.values())


def run_once(force: bool = False) -> str:
    """One sync, unless another worker is under way, or (unless `force`) one finished less than
    an interval ago. Returns what happened: "synced", "failed", "busy" or "fresh"."""
    now = timezone.now()
    if not force and _recently_done(now):
        return "fresh"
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
