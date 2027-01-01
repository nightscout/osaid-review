"""What the bot's comment about a test says (`body`), and posting it from a finished run's page, as
the bot GitHub App (github/commenter.py), when a person who may start the project's tests asks for
it and the project allows it ([projects.<key>.run_comments] post = true). Where the bot comments on
every test that ends (publicruns.autocomment), the button is for the runs that have no comment: ones
from before, and ones GitHub refused.

The comment has the form of publicruns.layout. Its details are the comment the strategy left behind
(its comment.md), as the run's page shows it, with these changes:
- @mentions are broken, so it pings nobody but the person who started the test;
- its screenshots stay inline only on pull requests of the accounts the project lists in
  `inline_images` ("*": every account). Where the tests upload them to a private repository,
  anyone else would see broken images; elsewhere each keeps its caption, and the comment says
  where the screenshots are. One that was never uploaded, still a path in the run's files, is
  dropped everywhere;
- it cannot end the fold it is in (publicruns.layout.contained).

A run's comment is posted once. Asking again after a refusal tries again.
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone
from django.utils.html import escape

from accounts.access import SignInAgain, decide_now
from github import GitHubUnavailable, commenter
from publicruns import layout
from registry import get_registry

from . import progress, results
from .models import COMPLETED, AuditEvent, TestRun

NOT_OFFERED = "This run has no comment that can be posted."
NOT_ALLOWED = "This project does not post test comments on pull requests."
NO_ACCESS = "Only people who may start this project's tests can post its comments."
UNCONFIRMED = "GitHub could not confirm that you may post this comment. Nothing was posted."
SIGN_IN = (
    "Sign in with GitHub again to post this comment: GitHub no longer accepts your last "
    "sign-in. Nothing was posted."
)
ALREADY = "This comment is already posted, or being posted."
# A claim older than this was left by a request that died mid-post, and may be taken again
CLAIM_SECONDS = 300

# An image, and the <br> a test puts between it and its caption
IMAGE = re.compile(r"(?:!\[[^\]\n]*\]\([^)\s]+\)|<img\b[^>\n]*>)(?:<br>)?", re.IGNORECASE)
# One the test could not upload: a path among the run's files, which GitHub cannot show
NOT_UPLOADED = re.compile(r"!\[[^\]\n]*\]\((?!https://)[^)\s]+\)(?:<br>)?")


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
        and not run.comment_due  # the bot is about to post it (publicruns.autocomment)
        and allowed(run.project_key)
    )


def inline_images(run: TestRun) -> bool:
    try:
        owners = get_registry().project(run.project_key).run_comments.inline_images
    except KeyError:
        return False
    return "*" in owners or run.repo.partition("/")[0].lower() in owners


MARKS = {"works": "✅", "partial": "🟡", "broken": "❌", "inconclusive": "⚠️"}


def _headline(run: TestRun) -> str:
    start = (
        f"{layout.mention(run.requested_login)} triggered an agentic test of this PR with "
        f"{escape(run.full_name)}."
    )
    if run.conclusion == "timed_out":
        return f"{start} It timed out."
    if run.conclusion != "success":
        return f"{start} It failed."
    if run.verdict in MARKS:
        verdict = f"{MARKS[run.verdict]}  {escape(commenter.quiet(run.verdict_line))}"
        return f"{start} The verdict was: <b>{verdict}</b>."
    return start + (" There was no verdict." if "verdict" in run.provides else " It finished.")


def _details(run: TestRun) -> str:
    if run.conclusion != "success":
        return progress.stopped_text(run)
    # a comment written for a verdict that could not be read would contradict the headline
    if run.comment.strip() and not (run.results_state == "too_large" and not run.verdict):
        return run.comment.strip()
    return run.summary.strip() or "The test left nothing that could be read."


def body(run: TestRun, page_url: str) -> str:
    """`page_url` is the run's public page where it has one, else its own."""
    tested = results.tested_commit(run)
    commit = tested.tested if tested and not tested.same else run.head_sha_at_request
    ours = f"An automated test of {commit}, not an approval. [The run's page]({page_url})."
    text = NOT_UPLOADED.sub("", _details(run))
    if not inline_images(run) and IMAGE.search(text):
        text = IMAGE.sub("", text)
        ours += (
            "\n\n_The screenshots are left out here: they are stored where only the testing "
            "repository's readers can see them. They are on the run's page, for people who can "
            f"sign in: {page_url.replace(run.public_path, run.path)}_"
        )
    text = commenter.quiet(text)
    return layout.with_agents_text(run.run_uuid, _headline(run), ours, text)


def hide_earlier(repo: str, number: int, posted_url: str, **kind) -> None:
    """Hides the bot's earlier comments of this kind on the pull request, which the audit log
    remembers: `kind` picks its events, so a test never hides a review or another test."""
    if posted_url:
        said = AuditEvent.objects.filter(repo=repo, number=number, **kind)
        commenter.hide_earlier(repo, posted_url, said.values_list("detail", flat=True))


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
    posted = commenter.post(run.repo, run.number, body(run, page_url))
    run.comment_url, run.comment_error = posted.url, posted.error
    run.comment_login, run.comment_at = login, timezone.now()
    run.save(update_fields=["comment_url", "comment_error", "comment_login", "comment_at"])
    _audit(run, login, AuditEvent.RUN_COMMENT, posted.url or posted.error, token)
    if posted.url:
        hide_earlier(
            run.repo,
            run.number,
            posted.url,
            action=AuditEvent.RUN_COMMENT,
            project_key=run.project_key,
            strategy_key=run.strategy_key,
        )
        return Outcome(True)
    return Outcome(False, posted.error, 502)
