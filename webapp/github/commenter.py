"""Posting a comment on a pull request as the bot App: the connection with `comments = true`
in webapp/config/projects.toml (registry.Connection.comments).

The bot App is separate from App A, which signs people in: App A stays read-only, so the tokens
of the people signed in with it can never write. The bot has Pull requests: Read and write and
nothing else that writes, and is installed on the accounts whose pull requests it may comment on.
Which installation covers a repository is what housekeeping last found, as for App A.

Every caller posts text the app wrote or a test strategy left behind, never a person's own
words, and only about something a person asked for. Nothing here retries: a refusal is said where
the comment was asked for, and the caller saves it.
"""

import logging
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
LIMITED = "GitHub asked the bot to wait before it comments again."
FAILED = "The comment could not be posted."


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


def _limited(response) -> bool:
    """Whether the refusal is a rate limit, which passes. Nothing was posted."""
    headers = getattr(response, "headers", {})
    return response.status_code in (403, 429) and (
        "Retry-After" in headers or headers.get("X-RateLimit-Remaining") == "0"
    )


def post(repo: str, number: int, body: str) -> Posted:
    """Comment on pull request `number` of `repo` as the bot. Never raises."""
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
            "POST",
            f"/repos/{repo}/issues/{int(number)}/comments",
            token,
            json={"body": body[:BODY_MAX]},
            raise_on_trouble=False,
        )
        if response.status_code == 201:
            return Posted(url=str(response.json().get("html_url", ""))[:500])
        if _limited(response):
            return Posted(error=LIMITED)
        if response.status_code in (401, 403, 404):
            return Posted(error=REFUSED)
        return Posted(error=f"GitHub answered {response.status_code} to the comment.")
    except GitHubUnavailable:
        return Posted(error=UNREACHABLE)
    except Exception as problem:  # the caller's work stands whatever happens to its comment
        logger.warning("comment on %s#%s failed: %s", repo, number, type(problem).__name__)
        return Posted(error=FAILED)
