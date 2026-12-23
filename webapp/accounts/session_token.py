"""The person's GitHub token, kept encrypted in their session. This is the only module that
reads or writes it.

D12: at most 8 hours (the token's own life, if shorter), never refreshed, gone at sign-out. The
session outlives it (`limit_session`): what then needs the token asks the person to sign in
again (accounts.access.SignInAgain). It is used for one thing, the permission rule, which asks
through `accounts.access.user_token`. It is never logged, never put in a run's inputs or
driver_state, and never passed to a driver or an adapter.

The session holds the Fernet ciphertext (SESSION_TOKEN_KEY) and when the token expires; the
raw token is never in session data, so a leaked session row or backup does not leak it.
"""

import logging
import time
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.sessions.backends.base import SessionBase
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

SESSION_KEY = "github_user_token"
MAX_LIFETIME_SECONDS = 8 * 3600


def fernet() -> Fernet:
    """The cipher for SESSION_TOKEN_KEY. ImproperlyConfigured, never showing the key, when it
    is missing or is not a Fernet key (32 bytes, url-safe base64)."""
    key = getattr(settings, "SESSION_TOKEN_KEY", "") or ""
    if not key.strip():
        raise ImproperlyConfigured(
            "SESSION_TOKEN_KEY is not set. Generate a Fernet key with `python -c "
            '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.'
        )
    try:
        return Fernet(key.strip().encode())
    except (ValueError, TypeError):
        raise ImproperlyConfigured(
            "SESSION_TOKEN_KEY is not a valid Fernet key (32 bytes, url-safe base64)."
        ) from None


def now() -> float:
    """The clock the token's expiry goes by (a function so tests can move it)."""
    return time.time()


def expiry_for(token_expires_at: datetime | None) -> datetime:
    """When the token stops being used: when GitHub says it expires, and within 8 hours."""
    limit = datetime.fromtimestamp(now(), UTC) + timedelta(seconds=MAX_LIFETIME_SECONDS)
    if token_expires_at is None:
        return limit
    if token_expires_at.tzinfo is None:
        token_expires_at = token_expires_at.replace(tzinfo=UTC)
    return min(limit, token_expires_at)


def store(session: MutableMapping[str, Any], token: str, expires_at: datetime) -> None:
    """Put the token, encrypted, in the session."""
    session[SESSION_KEY] = {
        "v": 1,
        "token": fernet().encrypt(token.encode()).decode(),
        "expires_at": expires_at.timestamp(),
    }


def limit_session(session: SessionBase) -> None:
    """End the session SESSION_COOKIE_AGE after this sign-in, however much it is used."""
    # A moment in time, not a number of seconds: a number would start again at every save
    session.set_expiry(
        datetime.fromtimestamp(now(), UTC) + timedelta(seconds=settings.SESSION_COOKIE_AGE)
    )


def load(session: MutableMapping[str, Any] | None) -> str | None:
    """The token, or None when there is none, it has expired, or it cannot be decrypted (the
    key was changed). Never raises for a damaged value."""
    if session is None:
        return None
    record = session.get(SESSION_KEY)
    if not isinstance(record, dict):
        return None
    try:
        if float(record["expires_at"]) <= now():
            return None
        return fernet().decrypt(str(record["token"]).encode()).decode()
    except (KeyError, TypeError, ValueError, InvalidToken):
        logger.warning("the session's GitHub token could not be read")
        return None


def clear(session: MutableMapping[str, Any]) -> None:
    session.pop(SESSION_KEY, None)
