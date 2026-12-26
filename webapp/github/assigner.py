"""Changing who a pull request is assigned to, as the bot App that posts comments
(github.commenter): the tokens of the people signed in can only read. GitHub takes the change with
Pull requests: Read and write, which the bot has for its comments already.

Whether the person asking may change it is the caller's to check (pulls.assign): the bot can on
every repository it is installed on. Offline local mode changes the invented data instead.
"""

import logging
from collections.abc import Collection
from dataclasses import dataclass

from django.conf import settings

from osaid_review.localmode import OFFLINE

from . import commenter
from .client import logins
from .gateway import GitHubError, GitHubUnavailable

logger = logging.getLogger(__name__)

MOST = 10  # GitHub's limit on one pull request
NOT_HERE = (
    "Assignees are changed only by the bot GitHub App, which this server does not sign in as."
)
NO_BOT = "No bot GitHub App is set up on this server, so assignees cannot be changed here."
NOT_INSTALLED = (
    "The bot GitHub App is not installed on this repository, so it cannot change its assignees."
)
REFUSED = "GitHub refused the change: the bot GitHub App needs Pull requests: Read and write."
UNREACHABLE = "GitHub could not be reached to change the assignees."
FAILED = "The assignees could not be changed."


@dataclass(frozen=True)
class Changed:
    """Who GitHub says the pull request is assigned to after the change (None: nothing was
    changed), and what went wrong. Both when only part of the change was made."""

    assignees: tuple[str, ...] | None = None
    error: str = ""


def available(repo: str) -> bool:
    """Whether the bot can change the assignees of `repo`'s pull requests, from where
    housekeeping last found it installed: never asks GitHub, so a page can say so."""
    mode = getattr(settings, "LOCAL_MODE", None)
    if mode:
        return mode == OFFLINE
    app = commenter.bot_app()
    try:
        return app is not None and app.installation_for_repo(repo) is not None
    except GitHubError:
        return False


def change(
    repo: str, number: int, *, add: Collection[str] = (), remove: Collection[str] = ()
) -> Changed:
    """Assign pull request `number` of `repo` to the logins `add` as well, and no longer to those
    in `remove`; anyone else it is assigned to stays. Never raises."""
    mode = getattr(settings, "LOCAL_MODE", None)
    if mode and mode != OFFLINE:
        return Changed(error=NOT_HERE)
    found: tuple[str, ...] | None = None
    try:
        if mode:
            from . import get_gateway

            found = get_gateway().assign(repo, number, add, remove)
        else:
            app = commenter.bot_app()
            if app is None:
                return Changed(error=NO_BOT)
            token = app.token_for_repo(repo)
            if not token:
                return Changed(error=NOT_INSTALLED)
            for method, people, done in (("POST", add, 201), ("DELETE", remove, 200)):
                if not people:
                    continue
                response = app._send(
                    method,
                    f"/repos/{repo}/issues/{int(number)}/assignees",
                    token,
                    json={"assignees": list(people)},
                    raise_on_trouble=False,
                )
                if response.status_code in (401, 403, 404):
                    return Changed(found, REFUSED)
                if response.status_code != done:
                    return Changed(found, f"GitHub answered {response.status_code} to the change.")
                found = logins(response.json()["assignees"])
    except GitHubUnavailable:
        return Changed(found, UNREACHABLE)
    except Exception as problem:  # the page says it failed, whatever it was
        logger.warning("assigning %s#%s failed: %s", repo, number, type(problem).__name__)
        return Changed(found, FAILED)
    # GitHub leaves out, without saying so, anyone who cannot be assigned
    assigned = {login.lower() for login in found or ()}
    left_out = [login for login in add if login.lower() not in assigned]
    if left_out:
        return Changed(
            found,
            f"GitHub did not assign {', '.join(left_out)}. It takes people with access to the "
            "repository, and those who commented on the pull request.",
        )
    return Changed(found)
