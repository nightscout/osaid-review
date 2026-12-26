"""Keeping a person's GitHub token going for as long as their session, which is 7 days.

The token from the sign-in lasts 8 hours and is in the session (accounts.session_token). The
refresh token that came with it is kept here, in a row of its own (accounts.models.GitHubRenewal)
with the tokens it is renewed to, all encrypted with the same key. The session holds only the
row's id: a request saves its session as it read it, which would put back a refresh token that
another request has used since, and GitHub takes each one once.

The row goes at sign-out, when GitHub refuses the refresh token, and with the first housekeeping
run after the session's end. It is never used past that end."""

import logging
from collections.abc import MutableMapping
from datetime import datetime, timedelta
from typing import Any

from cryptography.fernet import InvalidToken
from django.contrib.auth.signals import user_logged_out
from django.db import transaction
from django.db.models import Q
from django.dispatch import receiver
from django.utils import timezone

from github import user_tokens

from . import session_token
from .models import GitHubRenewal

logger = logging.getLogger(__name__)

SESSION_KEY = "github_renewal"
RETRY_SECONDS = 300


def _encrypt(value: str) -> str:
    return session_token.fernet().encrypt(value.encode()).decode()


def _decrypt(value: str) -> str:
    """The value, "" when there is none or it cannot be read (the key was changed)."""
    try:
        return session_token.fernet().decrypt(value.encode()).decode() if value else ""
    except InvalidToken:
        return ""


def _now() -> datetime:
    return datetime.fromtimestamp(session_token.now(), timezone.get_current_timezone())


def begin(session, user, refresh: str, expires_at: datetime) -> None:
    """Keep the refresh token of a sign-in, until the session ends. `expires_at` is when the
    token in the session does. Signing in again replaces the last one's."""
    end(session)
    if refresh:
        row = GitHubRenewal.objects.create(
            user=user,
            refresh=_encrypt(refresh),
            expires_at=expires_at,
            ends_at=session.get_expiry_date(),
        )
        session[SESSION_KEY] = str(row.pk)


def end(session) -> None:
    pk = session.pop(SESSION_KEY, None)
    if pk is not None:
        GitHubRenewal.objects.filter(pk=pk).delete()


def held(session: MutableMapping[str, Any] | None) -> GitHubRenewal | None:
    """The session's row, None when there is none to renew with."""
    pk = session.get(SESSION_KEY) if session is not None else None
    if pk is None:
        return None
    return GitHubRenewal.objects.filter(pk=pk, ends_at__gt=_now()).first()


def token_of(row: GitHubRenewal) -> str | None:
    """The token it was last renewed to, None once that has expired."""
    return (_decrypt(row.token) or None) if row.expires_at > _now() else None


def claim(row: GitHubRenewal) -> bool:
    """Whether the caller is to have it renewed in the background: its token has expired, and no
    page has asked in the last RETRY_SECONDS."""
    now = _now()
    if row.expires_at > now:
        return False
    free = Q(tried_at=None) | Q(tried_at__lte=now - timedelta(seconds=RETRY_SECONDS))
    return bool(GitHubRenewal.objects.filter(free, pk=row.pk).update(tried_at=now))


def renew(pk) -> str | None:
    """A token that works, asked of GitHub unless another request has just done so. None when the
    person signed out or GitHub refuses, and then only a new sign-in gives one. Raises
    GitHubUnavailable, which leaves the row for another try."""
    with transaction.atomic():
        # Held while GitHub is asked: two requests must not both use the refresh token
        row = GitHubRenewal.objects.select_for_update().filter(pk=pk, ends_at__gt=_now()).first()
        if row is None:
            return None
        token = token_of(row)
        if token is not None:
            return token
        refresh = _decrypt(row.refresh)
        try:
            if not refresh:
                raise user_tokens.Refused
            pair = user_tokens.renew(refresh)
        except user_tokens.Refused:
            logger.info("a sign-in's GitHub token could not be renewed")
            row.delete()
            return None
        row.token, row.refresh = _encrypt(pair.token), _encrypt(pair.refresh)
        row.expires_at = session_token.expiry_for(_now() + timedelta(seconds=pair.lasts))
        row.save(update_fields=["token", "refresh", "expires_at"])
        return pair.token


def prune() -> int:
    """Delete what sessions that ended without a sign-out left. Returns how many."""
    return GitHubRenewal.objects.filter(ends_at__lte=_now()).delete()[0]


@receiver(user_logged_out)
def _end_at_sign_out(sender, request=None, **kwargs) -> None:
    if hasattr(request, "session"):
        end(request.session)
