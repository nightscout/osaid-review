"""Checking a returning person's access again after their sign-in let them in on the saved answers
(accounts.adapter), so that only a first sign-in waits for GitHub.

A thread of the web worker asks GitHub what a first sign-in asks: every project's access rules
(accounts.access), then every private repository (accounts.repo_readers), with the person's own
GitHub token where the App cannot answer. The token is handed over in memory and nothing else
keeps it. Each part saves its answers as it finishes, and the person's next page goes by them:
someone whose access is gone is signed out there. What GitHub could not answer is not saved, so the
last saved answers stand, until the next sign-in or, where the App alone can answer, the next
housekeeping run.

The pull request sync that a sign-in wakes waits for this check, since both ask GitHub and a
worker has few turns at it (github.client.MAX_IN_FLIGHT): together they would hold up the first
page after the sign-in.

settings.SIGN_IN_RECHECK is "background", or "deferred" in the tests, which run it with
`run_deferred`.
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import connections
from django.http import HttpRequest

from github import GitHubUnavailable, get_gateway
from osaid_review import timing

from . import access, repo_readers

logger = logging.getLogger(__name__)

# GitHub calls at once: with one check at a time, the worker's other 2 turns are left for pages
WORKERS = 3

_STARTED = "_osaid_access_recheck"  # on the request that signed the person in
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="access-recheck")
_deferred: list[tuple] = []


def start(request: HttpRequest, user, token: str | None) -> None:
    """Check the person's access again once they are signed in. `token` is their GitHub token."""
    if settings.SIGN_IN_RECHECK == "deferred":
        _deferred.append((user, token))
    else:
        _pool.submit(_run, user, token)
    setattr(request, _STARTED, True)


def started(request: HttpRequest | None) -> bool:
    """Whether this request started a check, which wakes the pull request sync when it ends."""
    return getattr(request, _STARTED, False)


def _run(user, token: str | None) -> None:
    from pulls import background

    with timing.work("access_recheck") as stats:
        outcome = "failed"
        try:
            outcome = check(user, token)
        except Exception:
            logger.exception("checking access again after a sign-in failed")
        finally:
            connections.close_all()  # this thread's own
            stats.note(outcome=outcome)
    background.wake()


def run_deferred() -> int:
    """Run the checks held in "deferred" mode (tests). Returns how many ran."""
    ran = 0
    while _deferred:
        check(*_deferred.pop(0))
        ran += 1
    return ran


@timing.timed("access_recheck")
def check(user, token: str | None) -> str:
    """Ask GitHub again and save the answers. Returns "checked", or "unavailable" when GitHub
    could not be reached, which leaves the saved answers as they were."""
    login = user.get_username()
    try:
        decisions = access.decide_all(get_gateway(), login, token, access.granted_decisions(user))
    except GitHubUnavailable:
        return "unavailable"
    access.save(login, access.BROWSER, decisions)
    repo_readers.refresh(login, token, signing_in=True, workers=WORKERS)
    return "checked"
