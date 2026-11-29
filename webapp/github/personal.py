"""The personal token: what the local modes that read GitHub as the developer send.

Those modes are live-read and live-runs, plus real sign-in's stand-in for a connection that has
no App credentials. Every piece of code that wants the personal token asks `personal_token()`,
and nothing else reads it from the settings. It comes from one of two places:

- the GitHub CLI's session, when LOCAL_GITHUB_AUTH=gh (what ./run_local_gh.sh sets): the token
  of the account `gh auth status` shows for github.com;
- otherwise GITHUB_TOKEN, when it is set.

With the CLI's session the signed-in person is the CLI's account as well (`signs_in_as_gh`):
GitHub says who they are and what they may do, and the invented people are not used.

The CLI is asked (`gh auth token --hostname github.com`) when the token is first needed. Its
answer is kept for a minute, and asked for again at once when GitHub refuses it (`renew`, which
the HTTP client calls on a 401). So a `gh auth login`, `logout` or `switch` is picked up without
a restart. The token is never logged, and an error never carries any of the CLI's output.
"""

import shutil
import subprocess
import threading
import time

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from osaid_review.localmode import LIVE_READ, LIVE_RUNS

from .gateway import GitHubUnavailable

GH = "gh"
GH_HOST = "github.com"
GH_TIMEOUT = 10  # seconds; it reads a keyring or a file, so it answers quickly or not at all
GH_KEEP = 60.0  # seconds a token from the CLI is used before the CLI is asked again

_lock = threading.Lock()
# In this process's memory only, never in Django's cache, which may be a shared server without
# authentication or encryption (see osaid_review/caching.py)
_cached: tuple[str, float] | None = None  # (token, when the CLI gave it, on time.monotonic())


class GhSessionUnavailable(GitHubUnavailable, ImproperlyConfigured):
    """The GitHub CLI gave no token. Both kinds of caller handle it: the reads, which show it as
    GitHub being unreachable, and the run starts, which treat it as missing configuration.
    Carries none of the CLI's output."""


def uses_gh() -> bool:
    """Whether the personal token comes from the GitHub CLI's session."""
    return getattr(settings, "LOCAL_GITHUB_AUTH", "") == "gh"


def signs_in_as_gh() -> bool:
    """Whether the signed-in person is the GitHub CLI's account: live-read and live-runs with
    LOCAL_GITHUB_AUTH=gh (./run_local_gh.sh). Their access is then read from GitHub with the
    CLI's token, as it would be for anyone signed in to the deployed tool, and there is no
    switcher of invented people."""
    return uses_gh() and getattr(settings, "LOCAL_MODE", None) in (LIVE_READ, LIVE_RUNS)


def personal_token() -> str:
    """The personal token, or "" when there is none (GITHUB_TOKEN not set, and not asked to use
    the CLI). Raises GhSessionUnavailable when the CLI is to be used and gives no token."""
    if not uses_gh():
        return getattr(settings, "GITHUB_TOKEN", "") or ""
    global _cached
    with _lock:
        if _cached is None or time.monotonic() - _cached[1] >= GH_KEEP:
            _cached = (_ask_gh(), time.monotonic())
        return _cached[0]


def renew(refused: str) -> str | None:
    """A fresh token for one GitHub refused (a 401), if `refused` is the CLI's and the CLI now
    gives another. None otherwise: the 401 is then the answer."""
    if not refused or not uses_gh():
        return None
    global _cached
    with _lock:
        if _cached is None or _cached[0] != refused:
            return None
        _cached = None
        try:
            fresh = _ask_gh()
        except GhSessionUnavailable:
            return None
        _cached = (fresh, time.monotonic())
    return fresh if fresh != refused else None


def forget() -> None:
    """Drop the kept token, so the next use asks the CLI. For tests."""
    global _cached
    with _lock:
        _cached = None


def _ask_gh() -> str:
    gh = shutil.which(GH)
    if not gh:
        raise GhSessionUnavailable(
            "The GitHub CLI (gh) is not installed, so there is no session to read GitHub with."
        )
    try:
        result = subprocess.run(  # noqa: S603 - a fixed command; nothing in it comes from a request
            [gh, "auth", "token", "--hostname", GH_HOST],
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise GhSessionUnavailable("The GitHub CLI did not answer.") from None
    token = result.stdout.strip()
    if result.returncode != 0 or not token or any(c.isspace() for c in token):
        raise GhSessionUnavailable(
            f"The GitHub CLI is not signed in to {GH_HOST}: run gh auth login."
        )
    return token
