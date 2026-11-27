"""Local mode only: every request is signed in as the selected invented local user."""

from collections.abc import Callable

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from github.fixtures import simulate_outage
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
                "Automatic sign-in needs an offline, live-read or live-runs LOCAL_MODE: "
                "with real sign-in, GitHub signs people in."
            )
        assert_local_safe(settings.DEBUG, settings.DATABASES, settings.ALLOWED_HOSTS)
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not is_always_open(request.path):
            selected = find_local_user(request.session.get(SESSION_KEY)) or load_local_users()[0]
            if request.user.get_username() != selected.login:
                user, created = get_user_model().objects.get_or_create(username=selected.login)
                if created:
                    user.set_unusable_password()
                    user.save(update_fields=["password"])
                login(request, user, backend=settings.AUTHENTICATION_BACKENDS[0])
                # login() starts a new session when the user changes: remember the choice in it
                request.session[SESSION_KEY] = selected.login
        return self.get_response(request)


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
