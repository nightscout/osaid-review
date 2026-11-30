"""Running an autofill: the request (a row, then a detached process), the session itself
(`run_autofill`, which that process calls, and a task queue could call instead), and the rules a
page applies before it shows one (stale ones fail; one person's limit and duplicates).

`run_autofill(id)` claims the row (queued to running, in one UPDATE, so it runs once whoever
calls it), writes the context and the code into the work folder, runs the backend, has the form
check the answer, and saves the result. Every failure ends the row as failed with a sentence of
our own; what the tools said goes to the log in the work folder.
"""

import logging
import os
import socket
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone

from github import GitHubUnavailable, NotFound, get_gateway
from registry import get_registry
from registry.model import Strategy
from runs.forms import input_name

from . import answer, backends, context, prompt
from .models import FAILED, PENDING, QUEUED, RUNNING, SUCCEEDED, Autofill

logger = logging.getLogger(__name__)

DAILY_LIMIT = 20  # autofills one person may ask for in 24 hours
WINDOW = timedelta(hours=24)
# A session still pending this long after it began has stopped without saying so
STALE_AFTER = timedelta(seconds=backends.TIMEOUT_SECONDS + 120)
STOPPED = "It stopped before it finished."
TRACE_MAX = 400


def work_dir(autofill_id: int) -> Path:
    """Where one autofill keeps its files: under the app's data folder, beside local runs'."""
    return Path(settings.DATA_DIR) / "autofill" / str(int(autofill_id))


# ---------------------------------------------------------------- asking for one


def spawn(autofill: Autofill) -> None:
    """Starts `manage.py autofill_run <id>` detached, in a session of its own, with this app's
    environment (less CLAUDECODE, so a server started from Claude Code still starts a fresh
    session) and its output in the work folder's log. A process that cannot be started fails the
    autofill at once."""
    work = work_dir(autofill.pk)
    work.mkdir(parents=True, exist_ok=True)
    env = {name: value for name, value in os.environ.items() if name != "CLAUDECODE"}
    top = Path(settings.REPO_DIR)
    try:
        with open(work / "log.txt", "ab") as log:
            # This app's own interpreter and manage.py, and an id: nothing from the request
            process = subprocess.Popen(  # noqa: S603
                [sys.executable, str(top / "manage.py"), "autofill_run", str(int(autofill.pk))],
                cwd=top,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        logger.warning("autofill %s did not start: %s", autofill.pk, type(error).__name__)
        _finish(autofill.pk, FAILED, error="It could not be started on this server.")
        autofill.refresh_from_db()
        return
    Autofill.objects.filter(pk=autofill.pk).update(pid=process.pid, host=socket.gethostname())


def counted_today(user: Any) -> list[Autofill]:
    """What the person asked for in the last 24 hours, oldest first."""
    since = timezone.now() - WINDOW
    return list(
        Autofill.objects.filter(requested_by=user, created_at__gt=since).order_by("created_at")
    )


def next_available(user: Any):
    """When the person may ask for another, or None when they may now."""
    counted = counted_today(user)
    if len(counted) < DAILY_LIMIT:
        return None
    return counted[len(counted) - DAILY_LIMIT].created_at + WINDOW


def pending_like(user: Any, pull_id: int, project_key: str, strategy_key: str, head_sha: str):
    """The person's pending autofill of this pull request, strategy and commit, if any."""
    for found in Autofill.objects.filter(
        requested_by=user,
        pull_id=pull_id,
        project_key=project_key,
        strategy_key=strategy_key,
        head_sha=head_sha,
        status__in=PENDING,
    ).order_by("-created_at"):
        expire_if_stale(found)
        if found.is_pending:
            return found
    return None


# ---------------------------------------------------------------- stale ones


def _alive(pid: int) -> bool:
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


def is_stale(autofill: Autofill) -> bool:
    if not autofill.is_pending:
        return False
    began = autofill.started_at or autofill.created_at
    if timezone.now() - began > STALE_AFTER:
        return True
    here = autofill.host and autofill.host == socket.gethostname()
    return bool(autofill.pid and here and not _alive(autofill.pid))


def expire_if_stale(autofill: Autofill) -> None:
    """Fails a pending autofill whose process is gone, or that ran past its timeout. Only one
    still pending is changed, so one that has just finished keeps its result."""
    if is_stale(autofill):
        Autofill.objects.filter(pk=autofill.pk, status__in=PENDING).update(
            status=FAILED, error=STOPPED, finished_at=timezone.now()
        )
        autofill.refresh_from_db()


# ---------------------------------------------------------------- the session


class RowTrace:
    """The trace, saved on the row as each entry comes in, so the waiting page shows progress."""

    def __init__(self, autofill: Autofill) -> None:
        self.autofill = autofill
        self.began = timezone.now()
        self.autofill.trace = list(autofill.trace or [])

    def add(self, entry: dict[str, Any]) -> None:
        if len(self.autofill.trace) >= TRACE_MAX and entry.get("kind") != "result":
            return
        at = round((timezone.now() - self.began).total_seconds(), 1)
        self.autofill.trace.append({"at": at, **entry})
        Autofill.objects.filter(pk=self.autofill.pk).update(trace=self.autofill.trace)


def _finish(autofill_id: int, status: str, **fields: Any) -> None:
    Autofill.objects.filter(pk=autofill_id).update(
        status=status, finished_at=timezone.now(), **fields
    )


def _defaults(form) -> dict[str, Any]:
    """A value for every input of the form: its default for this repository, else blank."""
    found: dict[str, Any] = {}
    for field in form.declared:
        default = field.default_for(form.repo, form.role)
        if field.type == "choice":
            offered = [value for value, _ in form.fields[input_name(field)].choices]
            found[field.input] = default if default in offered else (offered[0] if offered else "")
        elif field.type == "bool":
            found[field.input] = bool(default)
        elif field.type == "number":
            found[field.input] = int(default if default is not None else (field.min or 0))
        else:
            found[field.input] = "" if default is None else str(default)
    return found


def _strategy(autofill: Autofill) -> tuple[str, Strategy]:
    try:
        project = get_registry().project(autofill.project_key)
        strategy = project.strategy(autofill.strategy_key)
    except KeyError:
        raise backends.AutofillError("This test strategy no longer exists.") from None
    if strategy.autofill is None:
        raise backends.AutofillError("This test strategy no longer offers autofill.")
    return project.name, strategy


def _session(autofill: Autofill, trace: RowTrace) -> None:
    project_name, strategy = _strategy(autofill)
    backend = backends.get(autofill.backend)
    work = work_dir(autofill.pk)
    work.mkdir(parents=True, exist_ok=True)
    gateway = get_gateway()
    try:
        detail, files = context.write_context(
            work,
            gateway,
            repo=autofill.repo,
            number=autofill.number,
            pull_id=autofill.pull_id,
            project=project_name,
            strategy=strategy,
            role=autofill.role,
        )
    except GitHubUnavailable:
        raise backends.AutofillError(
            "GitHub could not be reached to read the pull request."
        ) from None
    except NotFound:
        raise backends.AutofillError("GitHub would not show this pull request.") from None
    head = detail.info.head_sha
    if head != autofill.head_sha:  # pushed to since it was asked for: fill from what is there now
        autofill.head_sha = head
        Autofill.objects.filter(pk=autofill.pk).update(head_sha=head)
    if backend.needs_code:
        try:
            removed = context.write_code(
                work, gateway, repo=autofill.repo, head_repo=detail.info.head_repo or "", sha=head
            )
        except context.ContextError as error:
            raise backends.AutofillError(str(error)) from None
        except GitHubUnavailable:
            raise backends.AutofillError("GitHub could not be reached to read the code.") from None
        if removed:
            logger.info("autofill %s: removed %s from the code", autofill.pk, ", ".join(removed))
    form = answer.form_for(strategy, autofill.form_repo, autofill.role)
    instructions = prompt.instructions_field(form)
    job = backends.Job(
        work=work,
        schema=answer.schema(form),
        system_prompt=prompt.system_prompt(form),
        first_message=prompt.first_message(
            strategy=strategy,
            project_name=project_name,
            form=form,
            repo=autofill.repo,
            number=autofill.number,
            title=detail.info.title,
            head_sha=head,
            role=autofill.role,
        ),
        model=autofill.model,
        title=detail.info.title,
        defaults=_defaults(form),
        instructions=instructions.input if instructions else "",
        changed_files=tuple(change.path for change in files.files),
    )
    given, usage = backend.run(job, trace)
    values, reasons = answer.check(strategy, autofill.form_repo, autofill.role, given)
    _finish(autofill.pk, SUCCEEDED, values=values, reasons=reasons, usage=usage, error="")


def run_autofill(autofill_id: int) -> None:
    """Runs one queued autofill to its end. Does nothing for one that is not queued (another
    process has it, or it is over)."""
    claimed = Autofill.objects.filter(pk=autofill_id, status=QUEUED).update(
        status=RUNNING, started_at=timezone.now()
    )
    if not claimed:
        return
    autofill = Autofill.objects.select_related("pull__repository").get(pk=autofill_id)
    trace = RowTrace(autofill)
    try:
        _session(autofill, trace)
    except backends.AutofillError as error:
        trace.add({"kind": "error", "text": str(error)})
        _finish(autofill_id, FAILED, error=str(error)[:500], usage=error.usage)
    except Exception as error:
        # the type only: a message may carry the pull request's content
        logger.exception("autofill %s failed: %s", autofill_id, type(error).__name__)
        _finish(
            autofill_id,
            FAILED,
            error=f"Something went wrong ({type(error).__name__}). See the log.",
        )
