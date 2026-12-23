"""Posting a finished run's comment on its pull request, as the bot GitHub App
(github/commenter.py), when a person who may start the project's tests asks for it and the
project allows it ([projects.<key>.run_comments] post = true).

The comment is the one the strategy left behind (its comment.md), as the run's page
shows it, with three changes:
- @mentions are broken, so it pings nobody (the text repeats the testing agent's words);
- its screenshots stay inline only on pull requests of the accounts the project lists in
  `inline_images`. The tests upload them to a private repository, so anyone else would see
  broken images; elsewhere each keeps its caption, and the comment says where the screenshots are;
- a closing line says who asked for it, and links to the run.

A run's comment is posted once. Asking again after a refusal tries again.
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from accounts.access import SignInAgain, decide_now
from github import GitHubUnavailable, commenter
from registry import get_registry

from .models import COMPLETED, AuditEvent, TestRun

BODY_MAX = 60_000

NOT_OFFERED = "This run has no comment that can be posted."
NOT_ALLOWED = "This project does not post test comments on pull requests."
NO_ACCESS = "Only people who may start this project's tests can post its comments."
UNCONFIRMED = "GitHub could not confirm that you may post this comment. Nothing was posted."
SIGN_IN = (
    "Sign in with GitHub again to post this comment: your last sign-in is too old to check your "
    "access with. Nothing was posted."
)
ALREADY = "This comment is already posted, or being posted."
# A claim older than this was left by a request that died mid-post, and may be taken again
CLAIM_SECONDS = 300

# A markdown image, and the <br> a test puts between it and its caption
IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\s]+\)(?:<br>)?")


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str = ""
    status: int = 200
    sign_in: bool = False  # the person has to sign in with GitHub again first


def allowed(project_key: str) -> bool:
    registry = get_registry()
    if registry.comment_connection is None:
        return False
    try:
        return registry.project(project_key).run_comments.post
    except KeyError:
        return False


def offered(run: TestRun) -> bool:
    """Whether the run has a comment the button may post: a finished run whose strategy writes
    one, shown on its page, in a project that allows posting."""
    return (
        run.state == COMPLETED
        and run.conclusion == "success"
        and "comment" in run.provides
        and bool(run.comment.strip())
        # a comment written for a verdict that could not be read would contradict the page
        and not (run.results_state == "too_large" and not run.verdict)
        and allowed(run.project_key)
    )


def inline_images(run: TestRun) -> bool:
    try:
        owners = get_registry().project(run.project_key).run_comments.inline_images
    except KeyError:
        return False
    return run.repo.partition("/")[0].lower() in owners


def body(run: TestRun, page_url: str, login: str) -> str:
    text = run.comment.strip()
    if not inline_images(run) and IMAGE.search(text):
        text = IMAGE.sub("", text)
        text += (
            "\n\n_The screenshots are left out here: they are stored where only the testing "
            f"repository's readers can see them. They are on the run's page: {page_url}_"
        )
    text = commenter.quiet(text)
    footer = (
        f"\n\n<sub>Posted by osaid-review for {commenter.quiet(login)}, "
        f"from [test run {run.pk}]({page_url}).</sub>\n"
        f"<!-- osaid-review run {run.pk} -->\n"
    )
    if len(text) + len(footer) > BODY_MAX:
        text = text[: BODY_MAX - len(footer) - 200].rstrip() + (
            f"\n\n_The comment is cut here; the whole of it is on the run's page: {page_url}_"
        )
    return text + footer


def _audit(run: TestRun, login: str, action: str, detail: str, via_token=None) -> AuditEvent:
    return AuditEvent.objects.create(
        action=action,
        login=login,
        project_key=run.project_key,
        strategy_key=run.strategy_key,
        run=run,
        pull_id=run.pull_id,
        repo=run.repo,
        number=run.number,
        detail=detail,
        via_token=via_token,
    )


def post(request: HttpRequest, run: TestRun, page_url: str) -> Outcome:
    """Post the run's comment as the bot, after checking the person's access with GitHub now.
    Saves the comment's address, or why it could not be posted, on the run."""
    from .flow import via_token

    login = request.user.get_username()
    if run.comment_url:
        return Outcome(False, ALREADY, 409)
    if not allowed(run.project_key):
        return Outcome(False, NOT_ALLOWED, 403)
    if not offered(run):
        return Outcome(False, NOT_OFFERED, 409)
    token = via_token(request)
    try:
        decision = decide_now(request, run.project_key)
    except GitHubUnavailable:
        _audit(run, login, AuditEvent.RUN_COMMENT_REFUSED, UNCONFIRMED, token)
        return Outcome(False, UNCONFIRMED, 403)
    except SignInAgain:
        _audit(run, login, AuditEvent.RUN_COMMENT_REFUSED, SIGN_IN, token)
        return Outcome(False, SIGN_IN, 403, sign_in=True)
    if decision is None or not decision.allowed:
        _audit(run, login, AuditEvent.RUN_COMMENT_REFUSED, NO_ACCESS, token)
        return Outcome(False, NO_ACCESS, 403)
    # Claim it, so two presses post one comment
    now = timezone.now()
    claimed = (
        TestRun.objects.filter(pk=run.pk, comment_url="")
        .filter(
            Q(comment_at__isnull=True)
            | Q(comment_error__gt="")
            | Q(comment_at__lt=now - timedelta(seconds=CLAIM_SECONDS))
        )
        .update(comment_login=login, comment_at=now, comment_error="")
    )
    if not claimed:
        return Outcome(False, ALREADY, 409)
    posted = commenter.post(run.repo, run.number, body(run, page_url, login))
    run.comment_url, run.comment_error = posted.url, posted.error
    run.comment_login, run.comment_at = login, timezone.now()
    run.save(update_fields=["comment_url", "comment_error", "comment_login", "comment_at"])
    _audit(run, login, AuditEvent.RUN_COMMENT, posted.url or posted.error, token)
    if posted.url:
        return Outcome(True)
    return Outcome(False, posted.error, 502)
