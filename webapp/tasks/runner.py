"""Background tasks: work that takes minutes, done by a session of its own (never on the test
machines), with its state in a row of the task type's own model. The rows are the queue.

A type registers a `TaskType`: its kind, its model, the management command that runs one row, and
how long one may run. Every type's model has the same state fields (status, attempts, lease_until,
pid, host, created_at, started_at, finished_at, error, trace, requested_by), so the code here
works on any of them:

- `submit` is how a new row is started. A row waits until one of the TASKS_AT_ONCE places, shared
  by the whole site, is free (`reserve`: autofills before reviews, then the oldest).
- A row given a place is run by a detached `manage.py <command> <id>` process of this container
  (`spawn`), or, where TASKS_WAKE_QUEUE_URL is set, by the worker container (tasks.worker).
- `claim` moves a row from queued to running in one UPDATE, so it runs once whoever calls it. The
  session then holds it by a lease that `holding` renews; `finish` and `RowTrace` write only while
  it is still that session's, and raise `Lost` when it is not.
- `sweep` (every 30 seconds in runs.background, and at the end of each session) queues again a row
  whose lease ran out or whose process is gone, as a deploy or a crash leaves it, MAX_ATTEMPTS
  times in all; fails one that ran or waited past its limit; and starts what waits.
- `counted_today` / `next_available` are a person's daily limit for one type.

Autofill (autofill/) and agentic review (reviews/) are the types today.
"""

import logging
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection, models, transaction
from django.utils import timezone

from housekeeping.models import Fact

from . import wake

logger = logging.getLogger(__name__)

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
PENDING = (QUEUED, RUNNING)
WINDOW = timedelta(hours=24)

MAX_ATTEMPTS = 2  # the first, and one more when that was lost
LEASE = timedelta(seconds=90)
RENEW_SECONDS = 30
WAITS_AT_MOST = timedelta(hours=1)
NEVER_STARTED = "It waited too long to start. Ask again."
TURN = "tasks:reserved_at"  # the row `reserve` locks


class Lost(Exception):
    """The row is no longer this session's: its lease ran out and it was given to another."""


@dataclass(frozen=True)
class TaskType:
    kind: str  # also the work folder's name under DATA_DIR
    model: type[models.Model]
    command: str  # the manage.py command that runs one row, given its id
    run: Callable[[int], None]  # runs one queued row to its end
    stale_after: timedelta  # running this long after it began: it is stuck
    stopped: str  # the row's error when it is found stopped for good
    order: int = 0  # the lower goes first when both wait for a place


_TYPES: dict[str, TaskType] = {}


def register(task_type: TaskType) -> None:
    _TYPES[task_type.kind] = task_type


def get(kind: str) -> TaskType:
    return _TYPES[kind]


def kinds() -> list[str]:
    return sorted(_TYPES)


def work_dir(kind: str, row_id: int) -> Path:
    """Where one row keeps its files: under the app's data folder, beside local runs'."""
    return Path(settings.DATA_DIR) / kind / str(int(row_id))


# ---------------------------------------------------------------- waiting for a place


def is_waiting(row: models.Model) -> bool:
    """Asked for, and not given a place yet."""
    return row.status == QUEUED and row.lease_until is None


def _waiting(task_type: TaskType) -> models.QuerySet:
    return task_type.model.objects.filter(status=QUEUED, lease_until=None)


def any_waiting() -> bool:
    return any(_waiting(task_type).exists() for task_type in _TYPES.values())


def reserve() -> list[tuple[TaskType, models.Model]]:
    """Give the free places to the rows that wait. Whoever gets a row back must run it."""
    if not any_waiting():
        return []
    now = timezone.now()
    Fact.objects.get_or_create(name=TURN, defaults={"value": "", "checked_at": now})
    given = []
    with transaction.atomic():
        # First, so that the row stays locked until the commit: two workers counting at once
        # would each see the same free place
        Fact.objects.filter(name=TURN).update(checked_at=now)
        free = settings.TASKS_AT_ONCE - sum(
            task_type.model.objects.filter(status__in=PENDING, lease_until__isnull=False).count()
            for task_type in _TYPES.values()
        )
        for task_type in sorted(_TYPES.values(), key=lambda t: t.order):
            if free <= 0:
                break
            for row in _waiting(task_type).order_by("created_at", "pk")[:free]:
                taken = (
                    _waiting(task_type)
                    .filter(pk=row.pk)
                    .update(
                        lease_until=now + LEASE,
                        attempts=models.F("attempts") + 1,
                        pid=None,
                        host=socket.gethostname(),
                    )
                )
                if taken:
                    row.refresh_from_db()
                    given.append((task_type, row))
                    free -= 1
    return given


def submit(row: models.Model) -> None:
    """Start a new row, or leave it waiting when every place is taken."""
    if settings.TASKS_WAKE_QUEUE_URL:
        wake.send()
        return
    sweep()
    row.refresh_from_db()


def start_waiting() -> None:
    """Start what waits, as far as there is room."""
    if settings.TASK_WORKER:
        return  # its own loop takes the next one (tasks.worker)
    if settings.TASKS_WAKE_QUEUE_URL:
        if any_waiting():
            wake.again()
        return
    for task_type, row in reserve():
        spawn(task_type, row)


# ---------------------------------------------------------------- running one


def spawn(task_type: TaskType, row: models.Model) -> bool:
    """Starts `manage.py <command> <id>` detached for a row given a place, in a session of its
    own, with the app's environment less CLAUDECODE, and its output in the work folder's log.
    False (and the row failed) when the process could not be started."""
    kind = task_type.kind
    work = work_dir(kind, row.pk)
    work.mkdir(parents=True, exist_ok=True)
    env = {name: value for name, value in os.environ.items() if name != "CLAUDECODE"}
    top = Path(settings.REPO_DIR)
    command = [task_type.command, *([kind] if task_type.command == "task_run" else [])]
    try:
        with open(work / "log.txt", "ab") as log:
            # This app's own interpreter and manage.py, a command name and an id: nothing from
            # the request
            process = subprocess.Popen(  # noqa: S603
                [sys.executable, str(top / "manage.py"), *command, str(int(row.pk))],
                cwd=top,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        logger.warning("%s %s did not start: %s", kind, row.pk, type(error).__name__)
        held(row).update(
            status=FAILED,
            error="It could not be started on this server.",
            finished_at=timezone.now(),
            lease_until=None,
        )
        return False
    type(row).objects.filter(pk=row.pk, attempts=row.attempts).update(pid=process.pid)
    logger.info("%s %s started as process %s", kind, row.pk, process.pid)
    return True


def claim(model: type[models.Model], row_id: int, *related: str) -> models.Model | None:
    """Queued to running, once: the row, or None when another process has it or it is over."""
    now = timezone.now()
    taken = model.objects.filter(pk=row_id, status=QUEUED).update(
        status=RUNNING,
        started_at=now,
        lease_until=now + LEASE,
        pid=os.getpid(),
        host=socket.gethostname(),
    )
    return model.objects.select_related(*related).get(pk=row_id) if taken else None


def held(row: models.Model) -> models.QuerySet:
    """The row, only while it is as its holder has it: a claim is told from a later one of the
    same row by when it began."""
    return type(row).objects.filter(pk=row.pk, status=row.status, started_at=row.started_at)


def finish(row: models.Model, status: str, **fields: Any) -> None:
    """The session's end. Raises Lost, and changes nothing, when the row is not its own."""
    if not held(row).update(status=status, finished_at=timezone.now(), lease_until=None, **fields):
        raise Lost


def renew(row: models.Model) -> bool:
    return bool(held(row).update(lease_until=timezone.now() + LEASE))


def _keep_renewing(row: models.Model, over: threading.Event) -> None:
    while not over.wait(RENEW_SECONDS):
        try:
            if not renew(row):
                return  # over, or lost: the session's next write says which
        except Exception as error:  # the database for a moment: the lease outlives two tries
            logger.warning("a lease was not renewed: %s", type(error).__name__)
        finally:
            connection.close()  # this thread's own, back to the pool


@contextmanager
def holding(row: models.Model) -> Iterator[None]:
    """Keeps a claimed row's lease while its session runs. A session that lost its row stops
    here, leaving the row to whoever has it."""
    over = threading.Event()
    thread = threading.Thread(
        target=_keep_renewing, args=(row, over), name="task-lease", daemon=True
    )
    thread.start()
    try:
        yield
    except Lost:
        logger.warning("%s was given to another session: this one stops", row)
    finally:
        over.set()
        thread.join(5)


# ---------------------------------------------------------------- stale ones


def alive(pid: int) -> bool:
    """Whether the process runs. Reaps it when it is this process's child (a finished child would
    otherwise look alive as a zombie)."""
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass  # another process started it: ask the system
    except OSError:
        return False
    else:
        if done != 0:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _settle(
    row: models.Model, stale_after: timedelta, stopped: str, is_alive: Callable[[int], bool]
) -> bool:
    """Queues a lost row again, or fails one that is out of attempts or time. False when there was
    nothing to do. Only a row still as it was read is changed, so one that has just finished, or
    whose lease was just renewed, keeps what it has."""
    if row.status not in PENDING:
        return False
    now = timezone.now()
    if is_waiting(row):
        error = NEVER_STARTED if now - row.created_at > WAITS_AT_MOST else ""
    elif row.status == RUNNING and now - (row.started_at or row.created_at) > stale_after:
        error = stopped
    else:
        here = row.host and row.host == socket.gethostname()
        gone = bool(row.pid and here and not is_alive(row.pid))
        if not gone and (row.lease_until is None or row.lease_until > now):
            return False
        if row.attempts < MAX_ATTEMPTS:
            again = {"at": 0, "kind": "prep", "text": "It was interrupted, so it starts again"}
            queued = _as_read(row).update(
                status=QUEUED, lease_until=None, started_at=None, pid=None, host="", trace=[again]
            )
            if queued:
                logger.warning("%s was interrupted: queued again", row)
            return True
        error = stopped
    if not error:
        return False
    _as_read(row).update(status=FAILED, error=error, finished_at=now, lease_until=None)
    return True


def _as_read(row: models.Model) -> models.QuerySet:
    return held(row).filter(lease_until=row.lease_until, attempts=row.attempts)


def expire_if_stale(
    row: models.Model,
    stale_after: timedelta,
    stopped: str,
    is_alive: Callable[[int], bool] = alive,
) -> None:
    """For a page about to show the row: one found lost starts again, or fails, at once."""
    if _settle(row, stale_after, stopped, is_alive):
        start_waiting()
        row.refresh_from_db()


def settle_all() -> None:
    for task_type in _TYPES.values():
        for row in task_type.model.objects.filter(status__in=PENDING):
            _settle(row, task_type.stale_after, task_type.stopped, alive)


def sweep() -> None:
    settle_all()
    start_waiting()


def sweep_safely() -> None:
    """For the background sync: a sweep never breaks it."""
    try:
        sweep()
    except Exception:
        logger.exception("sweeping the background tasks failed")


# ---------------------------------------------------------------- while it runs


class RowTrace:
    """The trace, saved on the row as each entry comes in, so the waiting page shows progress."""

    limit = 400

    def __init__(self, row: models.Model) -> None:
        self.row = row
        self.began = timezone.now()
        self.row.trace = list(row.trace or [])

    @property
    def autofill(self) -> models.Model:
        """The row, by the name autofill's code has always used."""
        return self.row

    def add(self, entry: dict[str, Any]) -> None:
        if len(self.row.trace) >= self.limit and entry.get("kind") != "result":
            return
        at = round((timezone.now() - self.began).total_seconds(), 1)
        self.row.trace.append({"at": at, **entry})
        if not held(self.row).update(trace=self.row.trace):
            raise Lost


# ---------------------------------------------------------------- a person's daily limit


def counted_today(model: type[models.Model], user: Any) -> list[models.Model]:
    """What the person asked for in the last 24 hours, oldest first."""
    since = timezone.now() - WINDOW
    return list(
        model.objects.filter(requested_by=user, created_at__gt=since).order_by("created_at")
    )


def next_available(model: type[models.Model], user: Any, limit: int):
    """When the person may ask for another, or None when they may now."""
    counted = counted_today(model, user)
    if len(counted) < limit:
        return None
    return counted[len(counted) - limit].created_at + WINDOW
