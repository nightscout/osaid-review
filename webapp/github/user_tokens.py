"""Renewing the token GitHub gave a person at sign-in, with the refresh token that came with it.

Each renewal gives a new pair and ends the old one, so a refresh token works once. The two are
never logged or put in an exception."""

import logging
from dataclasses import dataclass

import requests
from django.conf import settings

from osaid_review import timing

from .gateway import GitHubUnavailable

logger = logging.getLogger(__name__)

URL = "https://github.com/login/oauth/access_token"
TIMEOUT = (5, 10)


class Refused(Exception):
    """GitHub will not renew with this refresh token, ever: it was used, revoked or expired."""


@dataclass(frozen=True, repr=False)
class Pair:
    token: str
    refresh: str
    lasts: int  # seconds, the token


@timing.github_call(hosts=("github.com",))
def _send(method: str, url: str, **kwargs) -> requests.Response:
    # An auth that does nothing keeps requests from adding credentials from a ~/.netrc file
    return requests.request(
        method, url, timeout=TIMEOUT, allow_redirects=False, auth=lambda r: r, **kwargs
    )


def renew(refresh: str) -> Pair:
    """A new token and refresh token for `refresh`. Raises Refused, or GitHubUnavailable for
    anything that does not say the refresh token is bad."""
    [app] = settings.SOCIALACCOUNT_PROVIDERS["github"]["APPS"]
    try:
        response = _send(
            "POST",
            URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": app["client_id"],
                "client_secret": app["secret"],
                "grant_type": "refresh_token",
                "refresh_token": refresh,
            },
        )
        answer = response.json()
    except requests.RequestException:  # not JSON included
        raise GitHubUnavailable("GitHub could not renew a sign-in.") from None
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("error") == "bad_refresh_token":
        raise Refused
    token, new_refresh = answer.get("access_token"), answer.get("refresh_token")
    lasts = answer.get("expires_in")
    if not (token and new_refresh and isinstance(lasts, int)):
        known = answer.get("error") == "incorrect_client_credentials"
        logger.warning(
            "github did not renew a sign-in: status %s%s",
            response.status_code,
            ", the App's client secret is wrong" if known else "",
        )
        raise GitHubUnavailable("GitHub could not renew a sign-in.")
    return Pair(token, new_refresh, lasts)
