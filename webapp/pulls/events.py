"""What GitHub's webhook said changed (pulls.webhook), and reading it again.

An event names a repository, and for a check the commit it ran on. A thread of the worker that
received it reads that repository's open pull requests, and the facts beside them (checks,
reviews, sizes) when a check moved on one of their head commits, as the sync does (pulls.sync).

- One push sends a burst of events, and every read of the facts costs GraphQL points. So the
  thread waits SETTLE_SECONDS for the rest of a burst, and reads one repository at most every
  settings.PULLS_EVENT_SECONDS; events that come sooner wait, and share the next read.
- The events are rows, so workers share them: taking them (`taken_until`) is what gives a
  repository's events to one worker. They are marked handled once the read is done, so one that
  failed is tried again, and one that a restart cut off is read by the next worker to start.
- The sync's timers (pulls.background) go on as before. They are what catches an event that was
  never delivered, and the repositories the App is not installed on, and by the time they have
  read everything a failing event is given up on.
"""

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import connections
from django.db.models import Q

from osaid_review import timing

from . import background, clock, repositories, sync
from .models import GitHubEvent, PullRequest, Repository

logger = logging.getLogger(__name__)

# The events the webhook asks for, with the actions that matter (None: all)
LISTS = {"pull_request": None, "pull_request_review": None}
CHECKS = {"check_run": ("created", "completed"), "status": None}
WANTED = LISTS | CHECKS

SAVED, REPEATED, IGNORED = "saved", "repeated", "ignored"

SETTLE_SECONDS = 3  # also lets GitHub's own lists catch up with the event
TAKEN_SECONDS = 120  # a read that died holding its events frees them after this
# Tens of thousands of events come in a day. A handled one only spaces out the reads and lets a
# repeated delivery be recognised, and a repeat missed costs one more read
KEPT = timedelta(hours=1)
PRUNE_BATCH = 5000

_wake = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()


# ---------------------------------------------------------------- receiving


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _repository(payload: dict) -> Repository | None:
    """The saved repository the event is about: by GitHub's id, which outlives a rename."""
    said = payload.get("repository")
    if not isinstance(said, dict):
        return None
    github_id = said.get("id")
    if isinstance(github_id, int):
        row = Repository.objects.filter(github_id=github_id).first()
        if row is not None:
            return row
    return repositories.named(_text(said.get("full_name"), 200))


def _commit(event: str, payload: dict) -> str:
    said = payload.get("check_run") if event == "check_run" else payload
    key = "head_sha" if event == "check_run" else "sha"
    return _text(said.get(key), 64) if event in CHECKS and isinstance(said, dict) else ""


def save(delivery: str, event: str, payload: dict) -> str:
    """Save an event worth reading for. Returns SAVED, REPEATED (GitHub delivered it before) or
    IGNORED (another event, or a repository the app does not know)."""
    action = _text(payload.get("action"), 40)
    if event not in WANTED or (WANTED[event] and action not in WANTED[event]):
        return IGNORED
    row = _repository(payload)
    if row is None:
        return IGNORED
    _, created = GitHubEvent.objects.get_or_create(
        delivery=delivery,
        defaults={
            "event": event,
            "action": action,
            "repository": row,
            "sha": _commit(event, payload),
            "received_at": clock.now(),
        },
    )
    return SAVED if created else REPEATED


# ---------------------------------------------------------------- reading


def wake() -> None:
    """Read what the waiting events are about, in this process's thread (started by the first)."""
    global _thread
    _wake.set()
    with _lock:
        if _thread is None or not _thread.is_alive():
            # A daemon, so that a wait never holds up a worker that is being replaced
            _thread = threading.Thread(target=_run_forever, name="pull-events", daemon=True)
            _thread.start()


def _run_forever() -> None:
    while True:
        _wake.clear()
        time.sleep(SETTLE_SECONDS)
        wait = None
        try:
            wait = run_once()
        except Exception:  # never let the thread die: it looks again once they are free
            logger.exception("reading what GitHub's events changed failed")
            wait = TAKEN_SECONDS
        finally:
            connections.close_all()  # this thread's connection back to the pool until next time
        _wake.wait(wait)


def run_once() -> float | None:
    """Read every repository whose events may be read now. Returns the seconds until the next
    waiting one may be, or None when none waits."""
    waiting: dict[int, list[GitHubEvent]] = {}
    for event in GitHubEvent.objects.filter(handled_at=None).select_related("repository"):
        waiting.setdefault(event.repository_id, []).append(event)
    if not waiting:
        return None
    now = clock.now()
    listed = {name.lower() for name in background.repos()}
    due: list[Repository] = []
    facts: set[int] = set()
    handled = 0
    waits: list[float] = []
    for pk, events in waiting.items():
        row = events[0].repository
        rows = GitHubEvent.objects.filter(
            Q(taken_until=None) | Q(taken_until__lte=now),
            pk__in=[event.pk for event in events],
            handled_at=None,
        )
        if row.full_name.lower() not in listed:
            rows.delete()
            continue
        busy = max((event.taken_until for event in events if event.taken_until), default=now)
        if busy > now:  # being read, or the read failed a moment ago
            waits.append(min((busy - now).total_seconds(), settings.PULLS_EVENT_SECONDS))
            continue
        last_read = _last_read(pk)
        if last_read is not None:
            left = timedelta(seconds=settings.PULLS_EVENT_SECONDS) - (now - last_read)
            if left > timedelta(0):
                waits.append(left.total_seconds())
                continue
        commits = {event.sha for event in events if event.event in CHECKS}
        # A check of a commit no open pull request is at changes no list. A push that is not
        # saved yet has an event of its own, whose read brings the new commit's checks too
        checked = (
            bool(commits)
            and PullRequest.objects.filter(
                repository=row, state="open", head_sha__in=commits
            ).exists()
        )
        if not checked and all(event.event in CHECKS for event in events):
            rows.delete()
            continue
        taken = rows.update(taken_until=now + timedelta(seconds=TAKEN_SECONDS))
        if not taken:  # another worker has them
            continue
        handled += taken
        due.append(row)
        if checked:
            facts.add(pk)
    if due:
        taken_for = [row.pk for row in due]  # a read can find a row is another, and delete it
        with timing.work("pull_events") as stats:
            stats.note(events=handled, repositories=len(due))
            unread = sync.refresh_changed(due, facts)
            stats.note(unread=len(unread))
        for pk in taken_for:
            if _done([event.pk for event in waiting[pk]], now, failed=pk in unread):
                waits.append(settings.PULLS_EVENT_SECONDS)
        prune(batches=1)
    return min(waits) if waits else None


def _last_read(repository_id: int) -> datetime | None:
    return (
        GitHubEvent.objects.filter(repository_id=repository_id, handled_at__isnull=False)
        .order_by("-handled_at")
        .values_list("handled_at", flat=True)
        .first()
    )


def _done(events: list[int], read_at: datetime, *, failed: bool) -> int:
    """Mark events handled after their read. Returns how many stay, to be tried again: a failed
    read's, until the timers have been round."""
    rows = GitHubEvent.objects.filter(pk__in=events, handled_at=None)
    if not failed:
        rows.update(handled_at=read_at, taken_until=None)
        return 0
    given_up = read_at - timedelta(seconds=settings.PULLS_SYNC_SECONDS)
    rows.filter(received_at__lte=given_up).update(handled_at=read_at, taken_until=None)
    again = clock.now() + timedelta(seconds=settings.PULLS_EVENT_SECONDS)
    return rows.update(taken_until=again)


def prune(batches: int | None = None) -> int:
    """Delete the events handled more than KEPT ago, PRUNE_BATCH at a time so that no delete is
    long: one batch after each read, all of them in housekeeping. Returns how many."""
    old = GitHubEvent.objects.filter(handled_at__lt=clock.now() - KEPT).order_by("handled_at")
    total = done = 0
    while batches is None or done < batches:
        deleted, _ = GitHubEvent.objects.filter(pk__in=old.values("pk")[:PRUNE_BATCH]).delete()
        total += deleted
        done += 1
        if deleted < PRUNE_BATCH:
            break
    return total
