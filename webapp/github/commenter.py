"""Posting a comment on a pull request as the bot App: the connection with `comments = true`
in webapp/config/projects.toml (registry.Connection.comments).

The bot App is separate from App A, which signs people in: App A stays read-only, so the tokens
of the people signed in with it can never write. The bot has Pull requests: Read and write and
nothing else that writes, and is installed on the accounts whose pull requests it may comment on.
Which installation covers a repository is what housekeeping last found, as for App A.

Every caller posts text the app wrote or a test strategy left behind, never a person's own
words, and only after a person asked for it, or for the run it is about. Nothing here retries: the
caller saves a refusal, and says it where the comment was asked for.
"""

import logging
import re
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from registry import get_registry

from .gateway import GitHubUnavailable

logger = logging.getLogger(__name__)

BODY_MAX = 65_000  # GitHub refuses a comment over 65,536 characters
NOT_HERE = "Comments are posted only by the bot GitHub App, which this server does not sign in as."
NO_BOT = "No bot GitHub App is set up on this server, so nothing can be posted."
NOT_INSTALLED = (
    "The bot GitHub App is not installed on this repository, so it cannot comment there."
)
REFUSED = "GitHub refused the comment: the bot GitHub App needs Pull requests: Read and write."
UNREACHABLE = "GitHub could not be reached to post the comment."
FAILED = "The comment could not be posted."

COMMENT_ID = re.compile(r"#issuecomment-([0-9]+)$")


@dataclass(frozen=True)
class Posted:
    """The comment's address on GitHub, or why there is none. Exactly one is set."""

    url: str = ""
    error: str = ""


def bot_app():
    """The bot App's client, or None where the config names no bot or its credentials are not
    set. A function of its own, so tests can stand in for it."""
    from . import apps

    connection = get_registry().comment_connection
    if connection is None:
        return None
    try:
        return apps.app_for(connection.name)
    except ImproperlyConfigured:
        return None


def quiet(text: str) -> str:
    """No @mentions: the text repeats a model's or a test's words, which may hold one. A
    zero-width space after each @ keeps the text readable and pings nobody."""
    return str(text).replace("@", "@​")


def post(repo: str, number: int, body: str) -> Posted:
    """Comment on pull request `number` of `repo` as the bot. Never raises."""
    return _write(repo, "POST", f"/repos/{repo}/issues/{int(number)}/comments", body)


def edit(repo: str, comment_url: str, body: str) -> Posted:
    """Replace the text of a comment `post` made, given its address. Never raises."""
    comment = COMMENT_ID.search(comment_url)
    if comment is None:
        return Posted(error=FAILED)
    return _write(repo, "PATCH", f"/repos/{repo}/issues/comments/{comment[1]}", body)


def _limited(response) -> bool:
    """Whether a 403 is GitHub asking for fewer calls, which it takes back later."""
    headers = getattr(response, "headers", {})
    return "Retry-After" in headers or headers.get("X-RateLimit-Remaining") == "0"


def _write(repo: str, method: str, path: str, body: str) -> Posted:
    if getattr(settings, "LOCAL_MODE", None):
        return Posted(error=NOT_HERE)
    app = bot_app()
    if app is None:
        return Posted(error=NO_BOT)
    try:
        token = app.token_for_repo(repo)
        if not token:
            return Posted(error=NOT_INSTALLED)
        response = app._send(
            method,
            path,
            token,
            json={"body": body[:BODY_MAX]},
            raise_on_trouble=False,
        )
        if response.status_code in (200, 201):
            return Posted(url=str(response.json().get("html_url", ""))[:500])
        if response.status_code in (401, 403, 404) and not _limited(response):
            return Posted(error=REFUSED)
        return Posted(error=f"GitHub answered {response.status_code} to the comment.")
    except GitHubUnavailable:
        return Posted(error=UNREACHABLE)
    except Exception as problem:  # the caller's work stands whatever happens to its comment
        logger.warning("comment on %s failed: %s", path, type(problem).__name__)
        return Posted(error=FAILED)
