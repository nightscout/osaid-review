"""A token on a request: `Authorization: Bearer osr_...`, under /api/ only.

The gate (accounts.middleware) reads it first, before any check of the person, so a token is
let in or refused exactly as a session is: `resolve` sets the request's user to the token's owner
and keeps the token on the request (`request.api_token`). A request with a token that is not
valid is refused with a 401 there and then; it never goes on as nobody, or as the session that
may be on the same request.

DRF then sees the same token (`BearerAuthentication`). It comes before SessionAuthentication, so a
token request is never asked for a CSRF token: a script holds no cookie a page could make a
browser send. A request without a token is the session's, with CSRF as before.
"""

from django.http import HttpRequest
from rest_framework import exceptions, permissions
from rest_framework.authentication import BaseAuthentication

from . import issue
from .models import ApiToken

SCHEME = "bearer"
REALM = 'Bearer realm="osaid-review"'
READ_ONLY = "This API token is read only. Make one that can read and write to do this."


def secret_from(request: HttpRequest) -> str | None:
    """The bearer token the request carries, or None when it carries none."""
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != SCHEME:
        return None
    return value.strip()


def resolve(request: HttpRequest) -> ApiToken | None:
    """The request's token, made the request's user. None for a request without one; Refused
    (issue.Refused) for one that is not an active token."""
    secret = secret_from(request)
    if secret is None:
        return None
    token = issue.find(secret)
    issue.touch(token)
    request.user = token.user
    request.api_token = token
    return token


def resolve_mcp(request: HttpRequest, resource: str) -> ApiToken | None:
    """The request's MCP access token, issued for `resource`, made the request's user. None for a
    request without a bearer token; Refused for any other token, a personal one included."""
    from . import oauth

    secret = secret_from(request)
    if secret is None:
        return None
    token = oauth.find_access(secret, resource)
    issue.touch(token)
    request.user = token.user
    request.api_token = token
    return token


def token_of(request) -> ApiToken | None:
    """The token a request came with (a Django or a DRF request), None for a session's."""
    inner = getattr(request, "_request", request)
    return getattr(inner, "api_token", None)


class BearerAuthentication(BaseAuthentication):
    def authenticate(self, request):
        token = token_of(request)
        if token is not None:
            return token.user, token
        if secret_from(request._request) is not None:  # not resolved by the gate: never let in
            raise exceptions.AuthenticationFailed(issue.INVALID)
        return None

    def authenticate_header(self, request) -> str:
        return REALM


class TokenScope(permissions.BasePermission):
    """A read-only token reads; only a token that can write (or a session) writes."""

    message = READ_ONLY
    code = "read_only_token"

    def has_permission(self, request, view) -> bool:
        token = token_of(request)
        return token is None or token.writes or request.method in permissions.SAFE_METHODS
