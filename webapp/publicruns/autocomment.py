"""The comment the bot posts on a pull request when a test or an agentic review ends: who triggered
it, what came of it, and its details folded, linking its public page (publicruns.layout for the
form, reviews.comment and runs.comment for the words).

Only where the project allows it ([projects.<key>.status_comments] post = true) and anyone may see
the run (publicruns.access), and only for a run a person asked for. A cancelled test gets none.

`ask` marks a run when it is asked for. `catch_up`, in the background sync's pass (runs.background,
one pass at a time), posts once it has ended, so a session that a worker starts again posts nothing.
A comment is claimed in the database before it is posted: a pass that dies half-way leaves none
rather than two.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from github import commenter
from registry import get_registry
from reviews import comment as review_comment
from reviews.models import AgenticReview
from runs import comment as run_comment
from runs.models import COMPLETED, START_FAILED, AuditEvent, TestRun
from runs.start import audit
from tasks.runner import PENDING

from .access import anyone_may_see, is_public

logger = logging.getLogger(__name__)

TRY_FOR = timedelta(hours=1)  # after it ended, while GitHub asks for fewer calls
TEST_NOTICE = (
    "When it ends, the bot comments on the pull request with the result, naming you and linking a "
    "page about the run, what to test included, that anyone can open."
)


def allowed(project_key: str) -> bool:
    if settings.LOCAL_MODE:
        return False
    try:
        return get_registry().project(project_key).status_comments.post
    except KeyError:
        return False


def offered(pull, project_key: str, strategy_key: str = "") -> bool:
    """Whether a run started now gets a comment. The pages, the API and the MCP tools say so
    before it is."""
    return (
        allowed(project_key)
        and commenter.bot_app() is not None
        and anyone_may_see(pull, project_key, strategy_key)
    )


def test_notice(pull, project_key: str, strategy_key: str) -> str:
    return TEST_NOTICE if offered(pull, project_key, strategy_key) else ""


def ask(request: HttpRequest, run) -> None:
    """Have the comment posted when this run, which the person has just started, ends."""
    if not offered(run.pull, run.project_key, getattr(run, "strategy_key", "")):
        return
    run.comment_due = True
    run.public_url = request.build_absolute_uri(run.public_path)[:500]
    run.save(update_fields=["comment_due", "public_url"])


def _over(run) -> bool:
    if isinstance(run, AgenticReview):
        return run.status not in PENDING
    if run.state == COMPLETED and run.conclusion == "success":
        return run.results_state != "pending"  # its result is still to be collected
    return run.state in (COMPLETED, START_FAILED)


def _says_nothing(run) -> bool:
    """Nobody on the pull request knows it was started, so there is nothing to take back."""
    return isinstance(run, TestRun) and (run.state == START_FAILED or run.conclusion == "cancelled")


def _advance(run) -> None:
    if not _over(run):
        return
    review = isinstance(run, AgenticReview)
    # a review asked for again is the same row, with a new `created_at`
    row = type(run).objects.filter(pk=run.pk, created_at=run.created_at, comment_url="")
    # a test's page has a button that posts it too, and goes by `comment_at` (runs.comment.post)
    claim = {} if review else {"comment_at": timezone.now()}
    if not row.filter(comment_due=True).update(comment_due=False, **claim):
        return
    if _says_nothing(run) or not allowed(run.project_key) or not is_public(run):
        if claim:
            row.update(comment_at=None)
        return  # or switched off, or made private, since
    words = review_comment if review else run_comment
    posted = commenter.post(run.repo, run.number, words.body(run, run.public_url))
    ended = run.finished_at if review else run.completed_at
    if posted.error == commenter.LIMITED and ended and timezone.now() - ended < TRY_FOR:
        row.update(comment_due=True)  # nothing was posted: the next pass tries again
        return
    saved = {"comment_url": posted.url, "comment_error": posted.error}
    if not review:
        saved["comment_login"] = run.requested_login
    row.update(**saved)
    audit(
        AuditEvent.REVIEW_COMMENT if review else AuditEvent.RUN_COMMENT,
        run.requested_login,
        project_key=run.project_key,
        strategy_key=getattr(run, "strategy_key", ""),
        pr=run.pull,
        run=None if review else run,
        repo=run.repo,
        number=run.number,
        detail=posted.url or posted.error,
    )
    kind = {"action": AuditEvent.REVIEW_COMMENT}
    if not review:
        kind = {
            "action": AuditEvent.RUN_COMMENT,
            "project_key": run.project_key,
            "strategy_key": run.strategy_key,
        }
    run_comment.hide_earlier(run.repo, run.number, posted.url, **kind)


def catch_up() -> None:
    for model in (TestRun, AgenticReview):
        due = model.objects.filter(comment_due=True).select_related("pull__repository")
        for run in due.order_by("pk"):
            try:
                _advance(run)
            except Exception:  # one run's comment never holds up the others', or the sync
                logger.exception("the comment of %s failed", run)
