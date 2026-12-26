"""Sign-in with GitHub, through allauth: App A's user authorization.

Signing in is the one moment the person's GitHub token exists, so it is also where access is
first decided. `pre_social_login` reads the access token off the login, works out which
projects the person may start tests in, and refuses the login (before anyone is signed in) if
there are none, or if GitHub could not be asked. Someone who has signed in before does not wait
for that: the answers saved in the database let them in (`access.lets_back_in`), and GitHub is
asked again once they are signed in (accounts.recheck). Only saved answers that let them in
nowhere are not enough to refuse them: GitHub is then asked first. The token goes into the session,
encrypted (accounts.session_token). The session lasts SESSION_COOKIE_AGE (7 days) from the
sign-in; the token lasts 8 hours at most, and is renewed until then with the refresh token
(accounts.renewal).

A person an administrator allowed by hand (accounts.grants) is decided the same way: the grant
is read for the user GitHub's account already belongs to, or, the first time they sign in, for
the user an administrator added under their login beforehand (`_awaited`), who then becomes
theirs.

allauth keeps nothing else of a person: no token (SOCIALACCOUNT_STORE_TOKENS is off), no email
address, and of GitHub's profile only the login and the numeric id.
"""

import logging
import re

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db.models import Q
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from requests import RequestException

from github import GitHubUnavailable, get_gateway
from osaid_review import timing

from . import access, renewal, session_token

logger = logging.getLogger(__name__)

LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
PENDING = "_osaid_pending_login"  # on the request, for the one request that signs the person in


def denied(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/denied.html", {"title": "Access denied"}, status=403)


def unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/unavailable.html", {"title": "Sign-in"}, status=503)


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        """There is no signup form and no password. Someone new arrives only through GitHub
        (the social adapter), and only if the access check lets them in."""
        return False


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def get_requests_session(self):
        """What allauth asks GitHub with: the code for a token, then who the person is."""
        session = super().get_requests_session()
        session.request = timing.github_call(hosts=("api.github.com", "github.com"))(
            session.request
        )
        return session

    def is_open_for_signup(self, request: HttpRequest, sociallogin) -> bool:
        return True  # a first sign-in with GitHub makes the user, after pre_social_login

    def pre_social_login(self, request: HttpRequest, sociallogin) -> None:
        login = sociallogin.account.extra_data.get("login")
        token = getattr(sociallogin, "token", None)
        access_token = getattr(token, "token", "") if token is not None else ""
        if not isinstance(login, str) or not LOGIN.fullmatch(login) or not access_token:
            raise ImmediateHttpResponse(denied(request))

        existing = sociallogin.is_existing
        awaited = None if existing else self._awaited(login)
        known = sociallogin.user if existing else awaited
        decisions = None  # let in on the saved answers
        if not (existing and access.lets_back_in(known, login)):
            decisions = self._ask_github(request, login, access_token, known)

        # The refresh token goes to accounts.renewal alone, once the person is signed in
        expires_at = session_token.expiry_for(getattr(token, "expires_at", None))
        refresh, token.token_secret = token.token_secret, ""
        session_token.store(request.session, access_token, expires_at)
        setattr(request, PENDING, (login, access_token, refresh, expires_at, decisions))

        # Keep no more of the person than the tool uses
        sociallogin.account.extra_data = {
            key: sociallogin.account.extra_data[key]
            for key in ("login", "id")
            if key in sociallogin.account.extra_data
        }
        sociallogin.email_addresses = []
        if awaited is not None:
            # GitHub's account becomes the sign-in of the user who was waiting for it
            sociallogin.connect(request, awaited)
        user = sociallogin.user
        user.email = ""
        self._claim_username(user, login)

    @staticmethod
    def _ask_github(request: HttpRequest, login: str, access_token: str, known) -> dict:
        try:
            decisions = access.decide_all(
                get_gateway(), login, access_token, access.granted_decisions(known)
            )
        except GitHubUnavailable:
            # Fail closed, and revoke nobody: the person simply is not signed in this time
            raise ImmediateHttpResponse(unavailable(request)) from None
        if not any(d.allowed for d in decisions.values()):
            raise ImmediateHttpResponse(denied(request))
        return decisions

    @staticmethod
    def _awaited(login: str):
        """The user an administrator added under this GitHub login before the person ever signed
        in (the admin's Add user, or manage.py make_admin), if there is one: active, with no
        GitHub account of its own yet, and given something to wait for (a group, a permission
        or staff). A first sign-in takes that row over instead of making a second user beside
        it. A row with nothing on it is not taken over: it is renamed out of the way, as any
        other holder of the name is (`_claim_username`)."""
        given = Q(is_staff=True) | Q(groups__isnull=False) | Q(user_permissions__isnull=False)
        return (
            get_user_model()
            .objects.filter(username__iexact=login, is_active=True, socialaccount__isnull=True)
            .filter(given)
            .order_by("pk")
            .first()
        )

    @staticmethod
    def _claim_username(user, login: str) -> None:
        """The user's name is their current GitHub login. A person who renamed on GitHub
        gets the new name; an older record that held it (another person's old login, or an
        invented local user) is renamed out of the way, so a name never means two people."""
        model = get_user_model()
        for other in model.objects.filter(username__iexact=login).exclude(pk=user.pk):
            other.username = f"{other.username}.old{other.pk}"
            other.save(update_fields=["username"])
        if user.username != login:
            user.username = login
            if user.pk:
                user.save(update_fields=["username"])

    def populate_user(self, request: HttpRequest, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        user.username = sociallogin.account.extra_data.get("login") or user.username
        user.email = user.first_name = user.last_name = ""  # the tool needs the login and no more
        return user

    def on_authentication_error(
        self, request: HttpRequest, provider, error=None, exception=None, extra_context=None
    ) -> None:
        """A failed or cancelled GitHub round trip. GitHub failing is the 503 page; anything
        else (cancelling, an expired or forged state) sends the person back to try again.
        Nothing about the failure, which could carry a code or a token, is shown or logged."""
        logger.warning(
            "github sign-in failed: %s", type(exception).__name__ if exception else error
        )
        if isinstance(exception, RequestException):
            raise ImmediateHttpResponse(unavailable(request))
        raise ImmediateHttpResponse(HttpResponseRedirect("/accounts/login/"))


@receiver(user_logged_in)
def keep_what_the_login_found(sender, request, user, **kwargs) -> None:
    """Signing in a different person starts a new session and empties the old one, so the token
    pre_social_login put in the session is put there again, now that the person is signed in.
    The access it asked GitHub about is saved as the answers their browser goes by
    (accounts.access). Someone let in on the answers already saved has them checked again now,
    in the background."""
    pending = getattr(request, PENDING, None) if request is not None else None
    if pending is None:
        return
    login, access_token, refresh, expires_at, decisions = pending
    SocialAccountAdapter._claim_username(user, login)  # allauth may have chosen another name
    session_token.store(request.session, access_token, expires_at)
    session_token.limit_session(request.session)
    renewal.begin(request.session, user, refresh, expires_at)
    delattr(request, PENDING)
    if decisions is not None:
        access.save(login, access.BROWSER, decisions)
        return
    from . import recheck

    recheck.start(request, user, access_token)


@receiver(user_logged_in)
def check_private_repositories(sender, request, user, **kwargs) -> None:
    """Work out which private repositories the person may read, now, so that no page has to ask
    GitHub (accounts.repo_readers). Runs after keep_what_the_login_found, which puts their GitHub
    token back in the session. A failure here never stops the sign-in: the last saved answers
    stand, and the next housekeeping run checks again. For someone let in on the saved answers,
    accounts.recheck does this after the sign-in."""
    from . import recheck, repo_readers

    if recheck.started(request):
        return
    try:
        token = access.user_token(request) if request is not None else None
        repo_readers.refresh(user.get_username(), token, signing_in=True)
    except Exception:
        logger.exception("checking private repositories at sign-in failed")
