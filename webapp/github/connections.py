"""The credential a strategy's connection uses to start, follow and cancel runs.

One function, one place. The token is never logged and never handed to a template.

A connection is a GitHub App registered in the config by name. Each uses only its own
installation (`CONN_<NAME>_INSTALLATION_ID`): the caller passes the connection name the run's
snapshot carries, so one strategy's connection is never used for another's.
"""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from osaid_review.localmode import (
    LIVE_READ,
    LIVE_RUNS,
    OFFLINE,
    REAL_SIGN_IN,
    connection_env_prefix,
)

from .gateway import GitHubUnavailable


class ConnectionUnavailable(GitHubUnavailable, ImproperlyConfigured):
    """GitHub would not give the connection a token. Both kinds of caller handle it: the ones
    that treat a missing connection as a start-up problem, and the ones that treat GitHub's
    answers as an outage. Carries no token."""


def _personal_token() -> str:
    token = getattr(settings, "GITHUB_TOKEN", "")
    if not token:
        raise ImproperlyConfigured("This local mode needs GITHUB_TOKEN.")
    return token


def _installation_token(name: str) -> str:
    from . import apps

    app = apps.app_for(name)  # ImproperlyConfigured, naming the variables, if not set up
    installation = app.creds.installation_id
    if installation is None:
        raise ImproperlyConfigured(
            f"The GitHub App connection {name!r} needs "
            f"{connection_env_prefix(name)}INSTALLATION_ID."
        )
    try:
        return app.installation_token(installation)
    except GitHubUnavailable:
        raise ConnectionUnavailable(
            f"GitHub did not give the connection {name!r} an installation token."
        ) from None


def _has_credentials(name: str) -> bool:
    from . import apps

    return not apps.missing_variables(name, installation=True)


def connection_token(name: str) -> str:
    """The token for the connection called `name`.

    Live-runs local mode: the developer's own token stands in for every connection. Offline and
    live-read: nothing, because the fake driver executes those runs; asking is a bug. Real
    sign-in local mode with LOCAL_REAL_RUNS: the connection's own App if its credentials are
    set, else the personal token as in live-runs. Otherwise (deployed, and real sign-in
    without real runs, where nothing asks): the connection's installation token, cached in
    process and renewed before it expires.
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
    if (
        mode == REAL_SIGN_IN
        and getattr(settings, "LOCAL_REAL_RUNS", False)
        and not _has_credentials(name)
    ):
        return _personal_token()
    return _installation_token(name)
