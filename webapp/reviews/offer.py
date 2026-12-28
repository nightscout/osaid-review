"""Who may ask for an agentic review, and asking for one.

A review is offered on any open pull request that a project lists (not in a fork it only shows,
Member.forks_off), to a person who may start that project's tests (their access decision for it,
as the testing tab reads it), on a server with a model backend (the same as Autofill's). Each
person has DAILY_LIMIT a day. There is one review per pull request and head commit: asking again
shows the one there is (a failed one may be asked for again; one auto-run skipped is started).

`request` is the one function that asks for one, so a page and anything else that starts reviews
apply the same checks; every request and refusal is in the audit log.
"""

from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.access import project_decisions
from autofill import backends as model_backends
from publicruns import autocomment
from publicruns.fields import new_run_uuid
from pulls.text import clock_time
from runs.models import AuditEvent
from runs.start import audit
from tasks.runner import FAILED, QUEUED

from . import comment, runner
from .models import BUTTON, SKIPPED, AgenticReview

CLOSED = "This pull request is closed."
OFF = "Agentic review is not available on this server."
UNKNOWN = "No project lists this pull request's repository."
CANNOT = "Agentic review is for people who can start this project's tests."
FORKS_OFF = "Agentic review is not offered on pull requests in forks of this project."


def project_for(resolution, asked: str) -> str:
    """The project a review goes by: the one asked for if it lists the pull request, else the first
    that does."""
    keys = list(resolution.project_keys)
    if asked in keys:
        return asked
    return keys[0] if keys else ""


def refusal(request: HttpRequest, pr, resolution, project_key: str) -> str:
    """Why this person may not ask for a review of this pull request, "" when they may."""
    if not pr.is_open:
        return CLOSED
    if not model_backends.active():
        return OFF
    if not project_key or project_key not in resolution.project_keys:
        return UNKNOWN
    if resolution.member(project_key).forks_off:  # a fork only shown (pulls.lookup)
        return FORKS_OFF
    decision = project_decisions(request).get(project_key)
    if decision is None or not decision.allowed:
        return CANNOT
    return ""


def used_up(user) -> str:
    when = runner.next_available(user)
    if when is None:
        return ""
    return (
        f"You have used your {runner.DAILY_LIMIT} agentic reviews for today. "
        f"The next is available at {clock_time(when)}."
    )


def existing(pr) -> AgenticReview | None:
    """This head commit's review, with a stale pending one failed first."""
    found = AgenticReview.objects.filter(pull=pr, head_sha=pr.head_sha).first()
    if found is not None:
        runner.expire_if_stale(found)
    return found


@dataclass(frozen=True)
class Asked:
    review: AgenticReview | None
    error: str = ""
    status: int = 200


def request(
    http: HttpRequest, pr, resolution, project_key: str, post_comment: bool = False
) -> Asked:
    """Asks for a review of the pull request's head as this person: the checks, then the row and
    its process. Returns the review (a new one, or the one this head already has) or a refusal."""
    login = http.user.get_username()
    project_key = project_for(resolution, project_key)
    refused = refusal(http, pr, resolution, project_key)
    status = 403
    if not refused:
        found = existing(pr)
        if found is not None and found.status not in (FAILED, SKIPPED):
            return Asked(found)
        refused = used_up(http.user)
        status = 429
    if refused:
        audit(AuditEvent.REVIEW_REFUSED, login, project_key=project_key, pr=pr, detail=refused)
        return Asked(None, refused, status)
    backend = model_backends.active()
    fields = {
        "repo": pr.repo,
        "number": pr.number,
        "project_key": project_key,
        "trigger": BUTTON,
        "status": QUEUED,
        "requested_by": http.user,
        "requested_login": login,
        "backend": backend,
        "model": model_backends.model_for(backend),
        # where the bot comments on every review, there is nothing more to ask for
        "post_comment": bool(
            post_comment
            and comment.allowed(project_key)
            and not autocomment.offered(pr, project_key)
        ),
        "comment_due": False,
        # what the bot said of a review that failed is not about this one
        "run_uuid": new_run_uuid(),
        "page_url": http.build_absolute_uri(f"{pr.path}review/")[:500],
        "error": "",
        "trace": [],
        "usage": {},
        "record": {},
        "tier": "",
        "pid": None,
        "host": "",
        "attempts": 0,
        "lease_until": None,
        "started_at": None,
        "finished_at": None,
        "comment_url": "",
        "comment_error": "",
    }
    try:
        with transaction.atomic():
            review, made = AgenticReview.objects.get_or_create(
                pull=pr, head_sha=pr.head_sha, defaults=fields
            )
            if not made:
                if review.status not in (FAILED, SKIPPED):
                    return Asked(review)  # asked for meanwhile
                # Asked for now: it waits, and counts towards the day's limit, from now on
                AgenticReview.objects.filter(pk=review.pk).update(
                    created_at=timezone.now(), **fields
                )
                review.refresh_from_db()
    except IntegrityError:  # another request made it first
        return Asked(AgenticReview.objects.get(pull=pr, head_sha=pr.head_sha))
    audit(
        AuditEvent.REVIEW,
        login,
        project_key=project_key,
        pr=pr,
        inputs={"head_sha": pr.head_sha, "post_comment": review.post_comment},
        detail=f"agentic review {review.pk}",
    )
    autocomment.ask(http, review)
    runner.spawn(review)
    return Asked(review)


def for_rail(request: HttpRequest, pr, resolution, context_project: str, current) -> dict:
    """The rail's Agentic review card: whether it offers the button (no review of this head yet,
    or one that failed or was skipped, and this person may ask), why not, and the latest finished
    review of an earlier head."""
    project_key = project_for(resolution, context_project)
    refused = refusal(request, pr, resolution, project_key)
    open_to_ask = current is None or current.status in (FAILED, SKIPPED)
    earlier = None
    if current is None or not current.record:
        earlier = (
            AgenticReview.objects.filter(pull=pr)
            .exclude(head_sha=pr.head_sha)
            .exclude(record={})
            .order_by("-created_at")
            .first()
        )
    return {
        "project_key": project_key,
        "button": open_to_ask and not refused,
        "refused": refused if open_to_ask else "",
        "status_comment": open_to_ask and not refused and autocomment.offered(pr, project_key),
        "blocked": used_up(request.user) if open_to_ask and not refused else "",
        "earlier": earlier,
    }
