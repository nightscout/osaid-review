from collections.abc import Callable
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render

from github import GitHubUnavailable
from osaid_review.localmode import AUTO_SIGN_IN_MODES

from .access import project_decisions
from .paths import API_PREFIX, SIGN_IN_PREFIX, is_always_open

# What the gate says under /api/, in the shape the API's own errors have
API_SIGN_IN = "Sign in to osaid-review with GitHub first; the API uses that session."
API_DENIED = "Access denied. osaid-review is limited to developers of its projects."
API_UNAVAILABLE = "Could not verify your access with GitHub. Try again later."


def _api_refusal(detail: str, code: str, status: int) -> JsonResponse:
    response = JsonResponse({"detail": detail, "code": code}, status=status)
    response["Cache-Control"] = "private, no-store"
    return response


class GateMiddleware:
    """Lets in only people whose access to at least one project was confirmed lately.

    Every path but the health check, static files and /accounts/ needs a signed-in person whose
    access was read from GitHub in the last ACCESS_RECHECK_SECONDS. Someone who passes no
    project's rule is signed out and refused. If GitHub cannot be reached nobody is let in on a
    first check and nobody is removed: the person sees an error and keeps what they had.

    Under /api/ the same answers are JSON: 403 with the code "not_authenticated" for nobody signed
    in (rather than a redirect to the sign-in page), "access_denied" for a refusal, and 503 with
    "github_unavailable" for an outage.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if is_always_open(request.path) or request.path.startswith(SIGN_IN_PREFIX):
            return self.get_response(request)
        api = request.path.startswith(API_PREFIX)
        if not request.user.is_authenticated:
            if api:
                return _api_refusal(API_SIGN_IN, "not_authenticated", 403)
            query = urlencode({"next": request.get_full_path()})
            return HttpResponseRedirect(f"{settings.LOGIN_URL}?{query}")
        try:
            decisions = project_decisions(request)
        except GitHubUnavailable:
            if api:
                return _api_refusal(API_UNAVAILABLE, "github_unavailable", 503)
            return render(request, "accounts/unavailable.html", {"title": "Sign-in"}, status=503)
        if not any(d.allowed for d in decisions.values()):
            if settings.LOCAL_MODE not in AUTO_SIGN_IN_MODES:
                logout(request)
            # With automatic sign-in the selected person stays signed in, so the refusal
            # persists and the footer can switch to someone else
            if api:
                return _api_refusal(API_DENIED, "access_denied", 403)
            return render(request, "accounts/denied.html", {"title": "Access denied"}, status=403)
        return self.get_response(request)
