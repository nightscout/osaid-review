"""Background tasks: work that takes minutes, done by a detached `manage.py` process on the app's
own containers (never the test machines), with its state in a row of the task type's own model.

A type registers a `TaskType`: its kind, its model, the management command that runs one row, and
how long one may stay pending before it counts as stopped. Every type's model has the same state
fields (status, pid, host, created_at, started_at, finished_at, error, trace, requested_by), so the
code here works on any of them:

- `spawn` starts `manage.py <command> <id>` detached, in a session of its own, with the app's
  environment less CLAUDECODE, and its output in the work folder's log. A process that cannot be
  started fails the row at once.
- `claim` moves a row from queued to running in one UPDATE, so it runs once whoever calls it.
- `is_stale` / `expire_if_stale` fail a pending row whose process is gone (on this computer), or
  that ran past its type's limit, leaving one that has just finished as it is.
- `RowTrace` saves what the session does on the row as it happens, for the waiting page.
- `counted_today` / `next_available` are a person's daily limit for one type.

Autofill (autofill/) and agentic review (reviews/) are the types today.
"""

import logging
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
PENDING = (QUEUED, RUNNING)
WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class TaskType:
    kind: str  # also the work folder's name under DATA_DIR
    model: type[models.Model]
    command: str  # the manage.py command that runs one row, given its id
    run: Callable[[int], None]  # runs one queued row to its end
    stale_after: timedelta  # pending this long after it began: it stopped without saying so
    stopped: str  # the row's error when it is found stopped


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


# ---------------------------------------------------------------- starting one


def finish(model: type[models.Model], row_id: int, status: str, **fields: Any) -> None:
    model.objects.filter(pk=row_id).update(status=status, finished_at=timezone.now(), **fields)


def spawn(row: models.Model, *, kind: str, command: list[str]) -> bool:
    """Starts `manage.py <command...>` detached for the row. False (and the row failed) when the
    process could not be started."""
    work = work_dir(kind, row.pk)
    work.mkdir(parents=True, exist_ok=True)
    env = {name: value for name, value in os.environ.items() if name != "CLAUDECODE"}
    top = Path(settings.REPO_DIR)
    try:
        with open(work / "log.txt", "ab") as log:
            # This app's own interpreter and manage.py, a command name and an id: nothing from
            # the request
            process = subprocess.Popen(  # noqa: S603
                [sys.executable, str(top / "manage.py"), *command],
                cwd=top,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        logger.warning("%s %s did not start: %s", kind, row.pk, type(error).__name__)
        finish(type(row), row.pk, FAILED, error="It could not be started on this server.")
        return False
    type(row).objects.filter(pk=row.pk).update(pid=process.pid, host=socket.gethostname())
    logger.info("%s %s started as process %s", kind, row.pk, process.pid)
    return True


def claim(model: type[models.Model], row_id: int) -> bool:
    """Queued to running, once: False when another process has it or it is over."""
    return bool(
        model.objects.filter(pk=row_id, status=QUEUED).update(
            status=RUNNING, started_at=timezone.now()
        )
    )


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


def is_stale(
    row: models.Model, stale_after: timedelta, is_alive: Callable[[int], bool] = alive
) -> bool:
    if row.status not in PENDING:
        return False
    began = row.started_at or row.created_at
    if timezone.now() - began > stale_after:
        return True
    here = row.host and row.host == socket.gethostname()
    return bool(row.pid and here and not is_alive(row.pid))


def expire_if_stale(
    row: models.Model,
    stale_after: timedelta,
    stopped: str,
    is_alive: Callable[[int], bool] = alive,
) -> None:
    """Fails a pending row whose process is gone, or that ran past its limit. Only one still
    pending is changed, so one that has just finished keeps its result."""
    if is_stale(row, stale_after, is_alive):
        type(row).objects.filter(pk=row.pk, status__in=PENDING).update(
            status=FAILED, error=stopped, finished_at=timezone.now()
        )
        row.refresh_from_db()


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
        type(self.row).objects.filter(pk=self.row.pk).update(trace=self.row.trace)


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
