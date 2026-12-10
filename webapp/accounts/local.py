"""Local mode only: every request is signed in automatically. As the selected invented local
user, or, reading GitHub with the GitHub CLI's session (./run_local_gh.sh), as the CLI's account.

The CLI's account is an administrator here (staff and superuser), and so is an invented person
whose entry in local_users.toml says `staff = true`, so /admin/ can be opened on this computer
without a command. That only ever promotes: what the admin itself changes about anyone stays.
"""

from collections.abc import Callable

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from github import GitHubError, get_gateway
from github.fixtures import simulate_outage
from github.personal import signs_in_as_gh
from osaid_review.localmode import AUTO_SIGN_IN_MODES, assert_local_safe

from .access import expire
from .local_users import find_local_user, load_local_users
from .paths import is_always_open

SESSION_KEY = "local_login"


class LocalAutoLoginMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        # Refuses to be installed anywhere but a local, SQLite, DEBUG setup
        if settings.LOCAL_MODE not in AUTO_SIGN_IN_MODES:
            raise ImproperlyConfigured(
                "Automatic sign-in needs an offline or live-read LOCAL_MODE: "
                "with real sign-in, GitHub signs people in."
            )
        assert_local_safe(
            settings.DEBUG,
            settings.DATABASES,
            settings.ALLOWED_HOSTS,
            getattr(settings, "LOCAL_LAN_HOSTS", frozenset()),
        )
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not is_always_open(request.path):
            gh = signs_in_as_gh()
            if gh:
                wanted = gh_login()
                if wanted is None:
                    context = {"title": "Sign-in"}
                    return render(request, "accounts/unavailable.html", context, status=503)
                staff = True
            else:
                selected = find_local_user(request.session.get(SESSION_KEY))
                selected = selected or load_local_users()[0]
                wanted, staff = selected.login, selected.staff
            if request.user.get_username() != wanted:
                user, created = get_user_model().objects.get_or_create(username=wanted)
                if created:
                    user.set_unusable_password()
                    user.save(update_fields=["password"])
                login(request, user, backend=settings.AUTHENTICATION_BACKENDS[0])
                if not gh:
                    # login() starts a new session when the user changes: keep the choice in it
                    request.session[SESSION_KEY] = wanted
            user = request.user
            if staff and not (user.is_staff and user.is_superuser):
                user.is_staff = user.is_superuser = True
                user.save(update_fields=["is_staff", "is_superuser"])
        return self.get_response(request)


def gh_login() -> str | None:
    """The login of the GitHub CLI's account, asked of GitHub with the CLI's token (the gateway
    keeps the answer for as long as the token is the same, so a gh auth switch signs the browser
    in as the other account). None when the CLI gives no token or GitHub will not say."""
    lookup = getattr(get_gateway(), "token_login", None)
    if lookup is None:
        return None
    try:
        return lookup()
    except GitHubError:
        return None


@require_POST
def switch_user(request: HttpRequest) -> HttpResponse:
    """Select which local user the browser is signed in as. Only routed in local mode."""
    selected = find_local_user(request.POST.get("login"))
    if selected is None:
        return HttpResponseBadRequest("Unknown local user.", content_type="text/plain")
    request.session[SESSION_KEY] = selected.login
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}):
        target = "/"
    return HttpResponseRedirect(target)


@require_POST
def set_outage(request: HttpRequest) -> HttpResponse:
    """Turn the simulated GitHub outage on or off ("state" is "on" or anything else for off).
    Only routed in local mode.

    Turning it on keeps the person's last access check, so the next pages show what an outage
    looks like while reading GitHub (saved lists, "as of" notices). "recheck" also marks that
    check old, so the next page asks GitHub again and shows the access outage page. Turning it
    off always re-checks, so the end of the outage is seen at once."""
    on = request.POST.get("state") == "on"
    simulate_outage(on)
    if not on or request.POST.get("recheck") == "1":
        expire(request)
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}):
        target = "/"
    return HttpResponseRedirect(target)
