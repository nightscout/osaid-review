"""Making, finding and revoking tokens. The only module that sees a secret."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.utils import timezone

from .models import PERSONAL, READ, SCOPES, WRITE, ApiToken

PREFIX = "osr_"
RANDOM_BYTES = 32  # secrets.token_urlsafe: 43 characters
SHOWN = 10  # characters of a token kept to tell it apart: "osr_" and 6 of the random part
EXPIRY_DAYS = (30, 90, 365)
DEFAULT_DAYS = 90
NAME_MAX = 100
TOUCH_SECONDS = 60  # last_used_at is written at most this often

INVALID = "This API token is not valid. It may have been revoked, or mistyped."
EXPIRED = "This API token has expired. Make a new one on the API tokens page."


class Refused(Exception):
    """A token that does not let anyone in, with the sentence a client reads."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def make(user, name: str, days: int, scope: str) -> tuple[ApiToken, str]:
    """A new personal token for `user`, and its secret, which is never seen again. ValueError for
    a name, a life or a scope outside what the page offers."""
    name = (name or "").strip()
    if not name or len(name) > NAME_MAX:
        raise ValueError(f"A name of 1 to {NAME_MAX} characters.")
    if days not in EXPIRY_DAYS:
        raise ValueError("A life of " + ", ".join(str(d) for d in EXPIRY_DAYS) + " days.")
    if scope not in dict(SCOPES):
        raise ValueError("Read and write, or read only.")
    secret = PREFIX + secrets.token_urlsafe(RANDOM_BYTES)
    token = ApiToken.objects.create(
        user=user,
        kind=PERSONAL,
        name=name,
        scope=scope,
        prefix=secret[:SHOWN],
        digest=digest(secret),
        expires_at=timezone.now() + timedelta(days=days),
    )
    return token, secret


def find(secret: str) -> ApiToken:
    """The active personal token whose secret this is. Refused for anything else: unknown,
    revoked or expired. Looked up by its hash, then compared in constant time."""
    if not isinstance(secret, str) or not secret.startswith(PREFIX) or len(secret) > 200:
        raise Refused(INVALID)
    wanted = digest(secret)
    token = ApiToken.objects.select_related("user").filter(digest=wanted, kind=PERSONAL).first()
    if token is None or not hmac.compare_digest(token.digest, wanted):
        raise Refused(INVALID)
    if token.revoked_at is not None or not token.user.is_active:
        raise Refused(INVALID)
    if token.expired:
        raise Refused(EXPIRED)
    return token


def touch(token: ApiToken) -> None:
    """Record that the token was used, at most once a TOUCH_SECONDS."""
    now = timezone.now()
    if token.last_used_at is not None and now - token.last_used_at < timedelta(
        seconds=TOUCH_SECONDS
    ):
        return
    ApiToken.objects.filter(pk=token.pk).update(last_used_at=now)
    token.last_used_at = now


def revoke(token: ApiToken) -> bool:
    """Revoke it now. False when it was already revoked."""
    done = ApiToken.objects.filter(pk=token.pk, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    token.refresh_from_db()
    return bool(done)


__all__ = ["READ", "WRITE", "Refused", "digest", "find", "make", "revoke", "touch"]
