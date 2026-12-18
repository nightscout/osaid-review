"""Checking GitHub for a pull request's page after the page was sent.

The page is drawn from the reads saved in the database (pulls.prdata, `KeptRead`), so it opens at
once. When one of the reads it showed is older than its time, `start` sets a check going in a
thread of this worker (`_check`): the reads are made again from GitHub (with their ETags, so an
unchanged one costs little) and saved, and the pull request's row records when the check finished
and whether it found anything different (PullRequest.page_check_at, page_checked_at,
page_check_failed, page_changed_at). The heading says when the page was synced and that GitHub is
being checked; the page asks `state` every few seconds (pr_views.sync_state, static/js/app.js) and
loads itself again when the check found something new, or says it is up to date.

settings.PULLS_PAGE_REFRESH says how:

- "background" (the default): as above.
- "inline" (the tests' default): nothing is checked after the page; an old read is read again
  while the page is drawn, as when these reads lived in the cache.
- "deferred" (for tests of this module): checks are queued and run by `run_deferred`.
"""

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import connections

from github import get_gateway
from osaid_review import timing

from . import clock
from .models import KeptRead, PullRequest

logger = logging.getLogger(__name__)

LOST_SECONDS = 90  # a check asked for this long ago that has not finished is taken as lost
WORKERS = 2  # checks at once in one web worker
KEPT_READ_DAYS = 14  # housekeeping deletes saved reads not read from GitHub for this long

Key = tuple[str, tuple]

_pool: ThreadPoolExecutor | None = None
_pool_pid: int | None = None
_lock = threading.Lock()
_deferred: list[tuple[int, list[Key], datetime]] = []


@dataclass(frozen=True)
class State:
    """What the page asks while it shows "Checking GitHub" (pr_views.sync_state)."""

    checking: bool  # a check is under way
    changed: bool  # a check found something new since the page was drawn (`since`)
    failed: bool  # the last check could not reach GitHub
    synced_at: datetime | None  # when the last check finished, if it did

    def as_json(self, now: datetime) -> dict[str, Any]:
        return {
            "checking": self.checking,
            "changed": self.changed,
            "failed": self.failed,
            "synced_seconds_ago": (
                None
                if self.synced_at is None
                else max(0, int((now - self.synced_at).total_seconds()))
            ),
        }


def start(pr: PullRequest, keys: list[Key]) -> bool:
    """Set a check of GitHub going for the reads `keys` of `pr`'s page, which were shown old.
    Returns whether the page should say it is checking GitHub (False where nothing is checked
    after the page: PULLS_PAGE_REFRESH "inline")."""
    mode = settings.PULLS_PAGE_REFRESH
    if mode == "inline" or not keys:
        return False
    now = clock.now()
    PullRequest.objects.filter(pk=pr.pk).update(page_check_at=now)
    if mode == "deferred":
        _deferred.append((pr.pk, list(keys), now))
    else:
        _executor().submit(_run, pr.pk, list(keys), now)
    return True


def state(pr: PullRequest, since: datetime | None) -> State:
    """The last check of `pr`'s page, as the page that was drawn at `since` should show it."""
    row = (
        PullRequest.objects.filter(pk=pr.pk)
        .values("page_check_at", "page_checked_at", "page_check_failed", "page_changed_at")
        .first()
    ) or {}
    asked = row.get("page_check_at")
    done = row.get("page_checked_at")
    changed_at = row.get("page_changed_at")
    now = clock.now()
    checking = (
        asked is not None
        and (done is None or done < asked)
        and asked > now - timedelta(seconds=LOST_SECONDS)
    )
    changed = changed_at is not None and (since is None or changed_at > since)
    return State(checking, changed, bool(row.get("page_check_failed")), done)


def synced_words(synced_at: datetime | None, now: datetime | None = None) -> str:
    """ "just now", "1 minute ago", "12 minutes ago", "3 hours ago", "2 days ago"."""
    if synced_at is None:
        return ""
    seconds = max(0, int(((now or clock.now()) - synced_at).total_seconds()))
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {word}{'' if count == 1 else 's'} ago"
    return "just now"


# ---- the check


def _executor() -> ThreadPoolExecutor:
    global _pool, _pool_pid
    with _lock:
        if _pool is None or _pool_pid != os.getpid():  # a forked worker has no threads
            _pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="page-check")
            _pool_pid = os.getpid()
        return _pool


def _run(pk: int, keys: list[Key], asked: datetime) -> None:
    """One check, in the pool. Logs one line however it ends, with its database and GitHub
    counts, so the log shows that checks run and what they cost, not only when one fails."""
    stats = timing.Stats()
    started = time.perf_counter()
    outcome = "failed"
    try:
        with timing.attached(stats):
            outcome = check(pk, keys, asked)
    except Exception:
        logger.exception("checking a pull request's page against GitHub failed")
        _finish(pk, changed=False, failed=True)
    finally:
        connections.close_all()  # this thread's own connections
        took = (time.perf_counter() - started) * 1000
        logger.info(
            "page check of pull request %s: %d reads, %s in %.0f ms; %s",
            pk,
            len(keys),
            outcome,
            took,
            timing.counts(stats),
        )


def run_deferred() -> int:
    """Run the checks queued in "deferred" mode (tests). Returns how many ran."""
    ran = 0
    while _deferred:
        pk, keys, asked = _deferred.pop(0)
        check(pk, keys, asked)
        ran += 1
    return ran


def check(pk: int, keys: list[Key], asked: datetime) -> str:
    """Read `keys` of the pull request's page again from GitHub and save them; then record that
    the check finished, whether it reached GitHub, and whether anything changed. The pull request
    itself is read first: when its head moved, the head's commits, files and checks are read at
    the new head. A read saved since `asked` (another check, another worker) is not read again.
    Returns how it ended: "changed", "unchanged" or "unavailable" (GitHub could not be read)."""
    from .prdata import PullData  # prdata starts checks: import it only when one runs

    pr = PullRequest.objects.select_related("repository").get(pk=pk)
    data = PullData(pr, get_gateway(), checking=asked)
    old_head = pr.head_sha
    data.detail()
    for name, args in keys:
        if name == "detail":
            continue
        if name in ("commits", "files"):
            if len(args) == 3 and args[2] == old_head:
                getattr(data, name)()
        elif name == "checks":
            sha = args[1] if len(args) == 2 else ""
            data.checks(pr.head_sha if sha == old_head else sha)
        elif name in ("timeline", "threads"):
            getattr(data, name)()
    _finish(pk, changed=data.changed, failed=data.unavailable)
    if data.unavailable:
        return "unavailable"
    return "changed" if data.changed else "unchanged"


def _finish(pk: int, *, changed: bool, failed: bool) -> None:
    now = clock.now()
    fields: dict[str, Any] = {"page_checked_at": now, "page_check_failed": failed}
    if changed:
        fields["page_changed_at"] = now
    PullRequest.objects.filter(pk=pk).update(**fields)


def prune() -> int:
    """Delete the saved reads not read from GitHub for KEPT_READ_DAYS: their pages have not been
    opened for that long (housekeeping). Returns how many."""
    old = clock.now() - timedelta(days=KEPT_READ_DAYS)
    deleted, _ = KeptRead.objects.filter(fetched_at__lt=old).delete()
    return deleted
