"""The credential a strategy's connection uses to start, follow and cancel runs.

One function, one place. The token is never logged and never handed to a template.
"""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from osaid_review.localmode import LIVE_READ, LIVE_RUNS, OFFLINE


def connection_token(name: str) -> str:
    """The token for the connection called `name`.

    Live-runs local mode: the developer's own token stands in for every connection. Offline and
    live-read: nothing, because the fake driver executes those runs; asking is a bug. Outside
    local mode: phase 2 replaces this with the App's installation token, from
    `CONN_<NAME>_APP_ID`, `CONN_<NAME>_PRIVATE_KEY` and `CONN_<NAME>_INSTALLATION_ID`.
    """
    mode = getattr(settings, "LOCAL_MODE", None)
    if mode == LIVE_RUNS:
        token = getattr(settings, "GITHUB_TOKEN", "")
        if not token:
            raise ImproperlyConfigured("Live-runs local mode needs GITHUB_TOKEN.")
        return token
    if mode in (OFFLINE, LIVE_READ):
        raise ImproperlyConfigured(
            f"No GitHub connection in {mode} local mode: the fake driver runs these tests."
        )
    raise NotImplementedError("GitHub App connections arrive in phase 2")
