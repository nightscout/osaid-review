"""The three things a person does to a run, as one sequence of checks each: look before starting
(the confirm step), start, and stop. The pages (runs.views) and the API (api.writes) both go
through here, so neither can do what the other would refuse; each only draws the outcome.

`confirm` is the form's POST: everything runs.start.prepare checks, with the person's access as
the session last knew it, then the limits. It starts nothing and saves nothing but the audit
entry of a refusal. `start` checks it all again from nothing, with the pull request read from
GitHub now and the person's access asked of GitHub now, then starts. The confirm step holds no
state of its own: whatever it showed, `start` trusts none of it.

`cancel` stops a run: only the person who started it, only while it is active, only when its
strategy can stop, and only while they still pass their project's rule, asked of GitHub now.
GitHubUnavailable passes through `confirm` and `start` with nothing started.
"""

import logging
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest

from accounts.access import SignInAgain, decide_now
from github import GitHubUnavailable, get_gateway
from osaid_review import timing
from publicruns import autocomment
from pulls import lookup

from . import execution, sync
from .models import START_FAILED, AuditEvent, TestRun
from .start import (
    InvalidValues,
    Prepared,
    Refused,
    audit,
    check_limits,
    prepare,
    start_run,
)

logger = logging.getLogger(__name__)

# The start reads the pull request (and its repository) from GitHub there and then, and starts
# nothing on a saved copy
UNCONFIRMED = (
    "GitHub could not confirm this pull request is still open, so nothing was started. "
    "Try again in a moment."
)
CANCEL_NOT_YOURS = "Only the person who started this test can stop it."
CANCEL_NO_ACCESS = (
    "You no longer have access to start tests in this project, so you cannot stop this run."
)
CANCEL_UNCONFIRMED = (
    "GitHub could not confirm your access just now, so this run was not stopped. "
    "Try again in a moment."
)
CANCEL_SIGN_IN = (
    "Sign in with GitHub again to stop this test: GitHub no longer accepts your last sign-in. "
    "It was not stopped."
)
CANCEL_CANNOT = "This strategy cannot be stopped once it has started."
CANCEL_NOT_SENT = (
    "The request to stop this test could not be sent. It is still running. Try again in a moment."
)

# What came of a confirm or a start
CONFIRM = "confirm"  # all checks pass: what the confirm page shows, to start
COMMAND = "command"  # a runner that starts nothing: its command, for these values
REFUSED = "refused"  # `refused` says why, with a status
INVALID = "invalid"  # the values do not fit the form: `form` carries the errors
UNCONFIRMED_PULL = "unconfirmed"  # GitHub could not read the pull request for the start
STARTED = "started"  # `run` (which may say it could not start: the driver refused)


@dataclass
class Outcome:
    kind: str
    pr: Any = None
    resolution: Any = None
    prepared: Prepared | None = None
    refused: Refused | None = None
    form: Any = None
    run: TestRun | None = None
    failed: lookup.Unconfirmed | None = None


def warning(prepared: Prepared) -> tuple[str, str] | None:
    """What the person must know before code from outside the team runs on someone's machines:
    the confirm page's warning, and the API's."""
    pr = prepared.pr
    reasons = []
    if pr.is_fork or prepared.resolution.fork:
        reasons.append("a fork")
    if pr.first_time:
        reasons.append("a first-time contributor")
    if not reasons:
        return None
    return (
        f"This pull request comes from {', by '.join(reasons)}.",
        "The test builds and runs that person's code on the machines named below. "
        "Read the changes on GitHub before you continue.",
    )


def request_values(post) -> dict:
    """What the person sent, as far as it can be stated without a valid form: for the audit
    entry of a refusal."""
    return {key[:64]: value[:200] for key, value in post.items() if key.startswith("f_")}


def audit_refusal(
    request: HttpRequest, pr, post, detail: str, *, repo: str = "", number: int | None = None
) -> None:
    audit(
        AuditEvent.START_REFUSED,
        request.user.get_username(),
        project_key=post.get("project", "")[:64],
        strategy_key=post.get("strategy", "")[:64],
        pr=pr,
        inputs=request_values(post),
        detail=detail,
        repo=repo,
        number=number,
        via_token=via_token(request),
    )


def via_token(request: HttpRequest):
    """The API token the request came with (tokens.auth), None for a browser session."""
    return getattr(request, "api_token", None)


def confirm(request: HttpRequest, owner: str, repo: str, number: int, post) -> Outcome:
    """The confirm step: would this start, and what exactly would it run? Starts nothing."""
    resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=True)
    try:
        prepared = prepare(request, resolution, pr, post)
    except Refused as refused:
        audit_refusal(request, pr, post, refused.message)
        return Outcome(REFUSED, pr, resolution, refused=refused)
    except InvalidValues as invalid:
        return Outcome(INVALID, pr, resolution, form=invalid.form)
    if not prepared.starts:
        return Outcome(COMMAND, pr, resolution, prepared=prepared)
    try:
        check_limits(request.user, prepared)
    except Refused as refused:
        return Outcome(REFUSED, pr, resolution, prepared=prepared, refused=refused)
    return Outcome(CONFIRM, pr, resolution, prepared=prepared)


@timing.timed("run_start")
def start(request: HttpRequest, owner: str, repo: str, number: int, post) -> Outcome:
    """Check everything again, then start the run. The pull request and its repository are read
    from GitHub now, never from a saved copy; every refusal is on record."""
    number = int(number)
    try:
        resolution, pr = lookup.find(owner, repo, number, get_gateway(), strict=True)
    except lookup.Unconfirmed as failed:
        audit_refusal(
            request, failed.saved, post, UNCONFIRMED, repo=f"{owner}/{repo}", number=number
        )
        return Outcome(UNCONFIRMED_PULL, failed.saved, failed.resolution, failed=failed)
    try:
        prepared = prepare(request, resolution, pr, post, live=True)
    except Refused as refused:
        audit_refusal(request, pr, post, refused.message)
        return Outcome(REFUSED, pr, resolution, refused=refused)
    except InvalidValues as invalid:
        errors = "; ".join(
            f"{name}: {' '.join(messages)}" for name, messages in invalid.form.errors.items()
        )
        audit_refusal(request, pr, post, f"The values do not fit the form. {errors}")
        return Outcome(INVALID, pr, resolution, form=invalid.form)
    if not prepared.starts:
        refused = Refused(f"{prepared.runner.label} starts nothing here: it gives a command.")
        audit_refusal(request, pr, post, refused.message)
        return Outcome(REFUSED, pr, resolution, prepared=prepared, refused=refused)
    try:
        check_limits(request.user, prepared)
    except Refused as refused:
        audit_refusal(request, pr, post, refused.message)
        return Outcome(REFUSED, pr, resolution, prepared=prepared, refused=refused)
    run = start_run(request.user, prepared, post.get("outcome", ""), via_token(request))
    if run.state != START_FAILED:
        autocomment.ask(request, run)
    return Outcome(STARTED, pr, resolution, prepared=prepared, run=run)


# ---------------------------------------------------------------- stopping a run


@dataclass
class Cancelled:
    """What came of a request to stop a run. `message` and `status` for a refusal (403, 409) or a
    backend that would not take it (502); `ended` when the run had already ended; `sign_in` when
    the person has to sign in with GitHub again first."""

    ok: bool
    message: str = ""
    status: int = 200
    ended: bool = False
    sign_in: bool = False


def _audit_cancel(request: HttpRequest, run: TestRun, action: str, detail: str) -> AuditEvent:
    return AuditEvent.objects.create(
        action=action,
        login=request.user.get_username(),
        project_key=run.project_key,
        strategy_key=run.strategy_key,
        run=run,
        pull_id=run.pull_id,
        repo=run.repo,
        number=run.number,
        inputs=run.inputs,
        detail=detail,
        via_token=via_token(request),
    )


def cancel(request: HttpRequest, run: TestRun) -> Cancelled:
    login = request.user.get_username()
    if run.requested_by_id != request.user.pk:
        return Cancelled(False, CANCEL_NOT_YOURS, 403)
    try:
        decision = decide_now(request, run.project_key)
    except GitHubUnavailable:
        _audit_cancel(request, run, AuditEvent.CANCEL_REFUSED, CANCEL_UNCONFIRMED)
        return Cancelled(False, CANCEL_UNCONFIRMED, 403)
    except SignInAgain:
        _audit_cancel(request, run, AuditEvent.CANCEL_REFUSED, CANCEL_SIGN_IN)
        return Cancelled(False, CANCEL_SIGN_IN, 403, sign_in=True)
    if decision is None or not decision.allowed:
        _audit_cancel(request, run, AuditEvent.CANCEL_REFUSED, CANCEL_NO_ACCESS)
        return Cancelled(False, CANCEL_NO_ACCESS, 403)
    if "cancel" not in run.capabilities:
        return Cancelled(False, CANCEL_CANNOT, 409)
    sync.follow(run)  # it may have ended since the page was drawn
    if run.state not in sync.FOLLOWED:
        return Cancelled(False, ended=True)
    event = _audit_cancel(request, run, AuditEvent.CANCEL, "Asked to stop the run.")
    try:
        execution.driver_for(run).cancel(run)
    except Exception:
        logger.exception("Could not cancel run %s", run.pk)
        event.detail = "Asked to stop the run. The backend did not accept it."
        event.save(update_fields=["detail"])
        run.save(update_fields=["driver_state"])
        return Cancelled(False, CANCEL_NOT_SENT, 502)
    run.cancelled_by_login = login
    run.cancelled_at = event.at
    run.save(update_fields=["cancelled_by_login", "cancelled_at", "driver_state"])
    sync.follow(run, 0)  # shows "Cancelled" at once where the backend already says so
    return Cancelled(True)
