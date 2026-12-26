"""The bot's status line on a pull request: who started a test or an agentic review, and how it
ended, linking its public page.

    **example-dev** triggered [Sample Simulator test](...)
    [Sample Simulator test](...) complete: Works as expected

It is one comment for each run. The second line is added to it by an edit, which GitHub notifies
nobody of. It is posted only where the project allows it ([projects.<key>.status_lines] post =
true) and anyone may see the run (publicruns.access), and only for a run a person asked for.

`ask` marks a run when it is asked for. `catch_up`, in the background sync's pass (runs.background,
one pass at a time), does the posting, so nobody waits for it, and a session that a worker starts
again posts nothing. A comment is claimed in the database before it is posted: a pass that dies
half-way leaves no line rather than two.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from github import commenter
from registry import get_registry
from reviews.models import AgenticReview
from runs.models import COMPLETED, START_FAILED, AuditEvent, TestRun
from runs.start import audit
from tasks.runner import FAILED, SUCCEEDED

from .access import anyone_may_see, is_public

logger = logging.getLogger(__name__)

DUE = "due"  # asked for, not posted yet
STARTED = "started"  # posted; the run has not ended, or the comment does not say so yet
ENDED = "ended"

TRY_FOR = timedelta(hours=1)  # after the run ended, while GitHub cannot be reached
FINAL = (commenter.NOT_HERE, commenter.NO_BOT, commenter.NOT_INSTALLED, commenter.REFUSED)
NOTICE = (
    "The bot says on the pull request that you started it and how it ends, with a link to the "
    "run's details, what to test included, that anyone can open."
)
MARK = "<!-- osaid-review status line -->"


def allowed(project_key: str) -> bool:
    if settings.LOCAL_MODE:
        return False
    try:
        return get_registry().project(project_key).status_lines.post
    except KeyError:
        return False


def offered(pull, project_key: str, strategy_key: str = "") -> bool:
    """Whether a run started now gets a line. The pages, the API and the MCP tools say so first."""
    return (
        allowed(project_key)
        and commenter.bot_app() is not None
        and anyone_may_see(pull, project_key, strategy_key)
    )


def test_notice(pull, project_key: str, strategy_key: str) -> str:
    return NOTICE if offered(pull, project_key, strategy_key) else ""


def ask(request: HttpRequest, run) -> None:
    """Have the line posted for a run this person has just started."""
    if not offered(run.pull, run.project_key, getattr(run, "strategy_key", "")):
        return
    run.status_line = DUE
    run.public_url = request.build_absolute_uri(run.public_path)[:500]
    run.status_comment_url = run.status_error = ""
    run.save(update_fields=["status_line", "public_url", "status_comment_url", "status_error"])


# ---------------------------------------------------------------- the words


def name(run) -> str:
    if isinstance(run, AgenticReview):
        return "Agentic review"
    return f"{run.project_name} {run.label}"


def ending(run) -> str:
    """How it ended, to follow its name; "" while it has not, or its result is not in yet."""
    if isinstance(run, AgenticReview):
        return {SUCCEEDED: f"complete: {run.headline}", FAILED: "failed"}.get(run.status, "")
    if run.state == START_FAILED:
        return "could not start"
    if run.state != COMPLETED:
        return ""
    if run.conclusion != "success":
        return {"cancelled": "cancelled", "timed_out": "timed out"}.get(run.conclusion, "failed")
    if run.results_state == "pending":
        return ""
    return f"complete: {run.verdict_display[0]}" if "verdict" in run.provides else "complete"


def body(run, ended: str) -> str:
    link = f"[{name(run)}]({run.public_url})"
    lines = [f"**{commenter.quiet(run.requested_login)}** triggered {link}"]
    if ended:
        lines.append(f"{link} {ended}")
    return "\n".join([*lines, MARK]) + "\n"


# ---------------------------------------------------------------- posting


def _as_read(run):
    """The row, only while its line is as it was read, and for the same asking: a review asked for
    again is the same row, with a new `created_at`."""
    return type(run).objects.filter(
        pk=run.pk,
        created_at=run.created_at,
        status_line=run.status_line,
        status_comment_url=run.status_comment_url,
    )


def _record(run, posted: commenter.Posted) -> None:
    audit(
        AuditEvent.STATUS_LINE,
        run.requested_login,
        project_key=run.project_key,
        strategy_key=getattr(run, "strategy_key", ""),
        pr=run.pull,
        run=run if isinstance(run, TestRun) else None,
        detail=posted.url or posted.error,
    )


def _post(run, ended: str) -> None:
    claimed = ENDED if ended else STARTED
    if not _as_read(run).update(status_line=claimed):
        return
    run.status_line = claimed
    posted = commenter.post(run.repo, run.number, body(run, ended))
    saved = {"status_comment_url": posted.url} if posted.url else {"status_line": ""}
    _as_read(run).update(status_error=posted.error[:300], **saved)
    _record(run, posted)


def _finish(run, ended: str) -> None:
    posted = commenter.edit(run.repo, run.status_comment_url, body(run, ended))
    at = run.finished_at if isinstance(run, AgenticReview) else run.completed_at
    if posted.error and posted.error not in FINAL and at and timezone.now() - at < TRY_FOR:
        return  # the next pass tries again: an edit made twice says the same
    _as_read(run).update(status_line=ENDED, status_error=posted.error[:300])
    _record(run, posted)


def _advance(run) -> None:
    ended = ending(run)
    if run.status_line == STARTED and not ended:
        return
    if not allowed(run.project_key) or not is_public(run):
        _as_read(run).update(status_line="")  # switched off, or made private, since
    elif run.status_line == DUE:
        _post(run, ended)
    else:
        _finish(run, ended)


def bring_up_to_date(run) -> None:
    """Say what there is to say of one run. Never raises."""
    if run.status_line not in (DUE, STARTED):
        return
    try:
        _advance(run)
    except Exception:  # one run's line never holds up the others', or what the caller does
        logger.exception("the status line of %s failed", run)


def catch_up() -> None:
    for model in (TestRun, AgenticReview):
        behind = model.objects.filter(status_line__in=(DUE, STARTED))
        for run in behind.select_related("pull__repository").order_by("pk"):
            bring_up_to_date(run)
