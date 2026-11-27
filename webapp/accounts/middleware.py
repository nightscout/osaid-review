from collections.abc import Callable
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render

from github import GitHubUnavailable
from osaid_review.localmode import AUTO_SIGN_IN_MODES

from .access import project_decisions
from .paths import SIGN_IN_PREFIX, is_always_open


class GateMiddleware:
    """Lets in only people whose access to at least one project was confirmed lately.

    Every path but the health check, static files and /accounts/ needs a signed-in person whose
    access was read from GitHub in the last ACCESS_RECHECK_SECONDS. Someone who passes no
    project's rule is signed out and refused. If GitHub cannot be reached nobody is let in on a
    first check and nobody is removed: the person sees an error and keeps what they had.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if is_always_open(request.path) or request.path.startswith(SIGN_IN_PREFIX):
            return self.get_response(request)
        if not request.user.is_authenticated:
            query = urlencode({"next": request.get_full_path()})
            return HttpResponseRedirect(f"{settings.LOGIN_URL}?{query}")
        try:
            decisions = project_decisions(request)
        except GitHubUnavailable:
            return render(request, "accounts/unavailable.html", {"title": "Sign-in"}, status=503)
        if not any(d.allowed for d in decisions.values()):
            if settings.LOCAL_MODE not in AUTO_SIGN_IN_MODES:
                logout(request)
            # With automatic sign-in the selected person stays signed in, so the refusal
            # persists and the footer can switch to someone else
            return render(request, "accounts/denied.html", {"title": "Access denied"}, status=403)
        return self.get_response(request)
