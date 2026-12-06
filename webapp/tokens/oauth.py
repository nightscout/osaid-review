"""The credentials of MCP clients: authorization codes, and the access and refresh tokens they are
exchanged for. The authorization server's endpoints (mcp.auth) call these; nothing else sees a
secret.

- A code lives CODE_SECONDS, is used once, and is bound to its client, redirect URI, PKCE
  challenge (S256), resource and scope. Used a second time, every token of its grant is revoked.
- An access token (osm_) lives ACCESS_SECONDS and is good only at the resource it was issued
  for: the MCP endpoint. It is not a personal API token, and a personal token is not one.
- A refresh token (osmr_) lives REFRESH_DAYS and is rotated on every use: the old one is revoked
  and a new pair issued. A refresh token used after it was rotated (a stolen copy, or a client
  that lost the race) revokes the whole grant.

Only SHA-256 digests are kept, as for personal tokens (tokens.issue).
"""

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import issue
from .models import MCP_ACCESS, MCP_REFRESH, READ, WRITE, ApiToken, AuthorizationCode, OAuthClient

ACCESS_PREFIX = "osm_"
REFRESH_PREFIX = "osmr_"
CODE_SECONDS = 300
ACCESS_SECONDS = 3600
REFRESH_DAYS = 30

READ_SCOPE = "osaid:read"
WRITE_SCOPE = "osaid:write"
SCOPES_SUPPORTED = (READ_SCOPE, WRITE_SCOPE)


class Invalid(Exception):
    """An OAuth error: `error` is its code (RFC 6749 5.2), `description` the sentence."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


def scope_of(requested: str) -> str:
    """Our scope (READ or WRITE) for an OAuth scope string. Write includes read. Nothing named is
    both: the consent page lets the person take write away."""
    names = set((requested or "").split())
    unknown = names - set(SCOPES_SUPPORTED)
    if unknown:
        raise Invalid("invalid_scope", "Unknown scope: " + " ".join(sorted(unknown)) + ".")
    if not names or WRITE_SCOPE in names:
        return WRITE
    return READ


def scope_string(scope: str) -> str:
    return f"{READ_SCOPE} {WRITE_SCOPE}" if scope == WRITE else READ_SCOPE


def _secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(issue.RANDOM_BYTES)


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ---------------------------------------------------------------- codes


def make_code(
    *, client: OAuthClient, user, redirect_uri: str, code_challenge: str, resource: str, scope: str
) -> str:
    code = secrets.token_urlsafe(issue.RANDOM_BYTES)
    AuthorizationCode.objects.create(
        digest=issue.digest(code),
        client=client,
        user=user,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        resource=resource,
        scope=scope,
        grant=secrets.token_hex(16),
        expires_at=timezone.now() + timedelta(seconds=CODE_SECONDS),
    )
    return code


def _issue_pair(user, client: OAuthClient, resource: str, scope: str, grant: str) -> dict:
    now = timezone.now()
    access, refresh = _secret(ACCESS_PREFIX), _secret(REFRESH_PREFIX)
    common = {"user": user, "client": client, "resource": resource, "scope": scope, "grant": grant}
    ApiToken.objects.create(
        kind=MCP_ACCESS,
        name=client.name,
        prefix=access[: issue.SHOWN],
        digest=issue.digest(access),
        expires_at=now + timedelta(seconds=ACCESS_SECONDS),
        **common,
    )
    ApiToken.objects.create(
        kind=MCP_REFRESH,
        name=client.name,
        prefix=refresh[: issue.SHOWN],
        digest=issue.digest(refresh),
        expires_at=now + timedelta(days=REFRESH_DAYS),
        **common,
    )
    OAuthClient.objects.filter(pk=client.pk).update(last_used_at=now)
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ACCESS_SECONDS,
        "refresh_token": refresh,
        "scope": scope_string(scope),
    }


def revoke_grant(grant: str) -> int:
    """Revoke every token of one consent. Returns how many were still active."""
    if not grant:
        return 0
    return ApiToken.objects.filter(grant=grant, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )


def exchange_code(
    *, code: str, client: OAuthClient, redirect_uri: str, verifier: str, resource: str
) -> dict:
    """The token endpoint's authorization_code grant."""
    if not code or not verifier:
        raise Invalid("invalid_request", "code and code_verifier are both needed.")
    with transaction.atomic():
        found = (
            AuthorizationCode.objects.select_for_update()
            .select_related("user")
            .filter(digest=issue.digest(code))
            .first()
        )
        if found is None or found.client_id != client.pk:
            raise Invalid("invalid_grant", "The code is not valid for this client.")
        replayed = found.used_at is not None
        if not replayed:
            found.used_at = timezone.now()
            found.save(update_fields=["used_at"])
    if replayed:
        # used twice: whatever it gave is revoked (outside the block above, so it holds)
        revoke_grant(found.grant)
        raise Invalid("invalid_grant", "The code has already been used.")
    if found.expires_at <= timezone.now():
        raise Invalid("invalid_grant", "The code has expired.")
    if found.redirect_uri != redirect_uri:
        raise Invalid("invalid_grant", "redirect_uri is not the one the code was given to.")
    if not hmac.compare_digest(found.code_challenge, s256(verifier)):
        raise Invalid("invalid_grant", "The code_verifier does not match the code_challenge.")
    if resource and resource != found.resource:
        raise Invalid("invalid_target", "The resource is not the one the code was given for.")
    if not found.user.is_active:
        raise Invalid("invalid_grant", "The person is no longer active.")
    return _issue_pair(found.user, client, found.resource, found.scope, found.grant)


def refresh(*, secret: str, client: OAuthClient, resource: str, scope: str) -> dict:
    """The token endpoint's refresh_token grant: rotate. A scope may be narrowed, never widened."""
    found = (
        ApiToken.objects.filter(digest=issue.digest(secret or ""), kind=MCP_REFRESH)
        .only("pk", "client_id", "revoked_at", "grant")
        .first()
    )
    if found is None or found.client_id != client.pk:
        raise Invalid("invalid_grant", "The refresh token is not valid for this client.")
    if found.revoked_at is not None:
        revoke_grant(found.grant)  # a rotated token used again: the grant is not safe
        raise Invalid("invalid_grant", "The refresh token has been used or revoked.")
    with transaction.atomic():
        found = ApiToken.objects.select_for_update().select_related("user").get(pk=found.pk)
        if found.revoked_at is not None:  # rotated by a request that got here first
            raise Invalid("invalid_grant", "The refresh token has been used or revoked.")
        if found.expired or not found.user.is_active:
            raise Invalid("invalid_grant", "The refresh token has expired.")
        if resource and resource != found.resource:
            raise Invalid("invalid_target", "The resource is not the one the token was given for.")
        wanted = scope_of(scope) if scope else found.scope
        if wanted == WRITE and found.scope != WRITE:
            raise Invalid("invalid_scope", "A refresh cannot add a scope the person did not give.")
        found.revoked_at = timezone.now()
        found.save(update_fields=["revoked_at"])
        # the access tokens it led to end with it
        ApiToken.objects.filter(grant=found.grant, kind=MCP_ACCESS, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        return _issue_pair(found.user, client, found.resource, wanted, found.grant)


def find_access(secret: str, resource: str) -> ApiToken:
    """The active MCP access token whose secret this is, issued for `resource`. issue.Refused
    for anything else: a personal token, a refresh token, another resource's, revoked or
    expired."""
    if not isinstance(secret, str) or not secret.startswith(ACCESS_PREFIX) or len(secret) > 200:
        raise issue.Refused(issue.INVALID)
    wanted = issue.digest(secret)
    token = (
        ApiToken.objects.select_related("user", "client")
        .filter(digest=wanted, kind=MCP_ACCESS)
        .first()
    )
    if token is None or not hmac.compare_digest(token.digest, wanted):
        raise issue.Refused(issue.INVALID)
    if token.revoked_at is not None or not token.user.is_active or token.expired:
        raise issue.Refused(issue.INVALID)
    if token.resource != resource:
        raise issue.Refused(issue.INVALID)
    return token


def revoke_secret(secret: str, client: OAuthClient | None) -> None:
    """RFC 7009: revoke the grant of a token of this client. Unknown tokens are ignored."""
    found = ApiToken.objects.filter(digest=issue.digest(secret or "")).first()
    if found is None or found.client_id is None:
        return
    if client is not None and found.client_id != client.pk:
        return
    revoke_grant(found.grant)


def connections(user) -> list[dict]:
    """The person's MCP clients with an active grant, for the API tokens page."""
    rows = (
        ApiToken.objects.filter(
            user=user,
            kind=MCP_REFRESH,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .select_related("client")
        .order_by("-created_at")
    )
    seen: dict[str, dict] = {}
    for row in rows:
        seen.setdefault(
            row.grant,
            {
                "grant": row.grant,
                "client": row.client,
                "scope": row.scope,
                "refreshed": row.created_at,
                "last_used_at": row.client.last_used_at if row.client else None,
            },
        )
    return list(seen.values())
