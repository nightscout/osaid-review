from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST, require_safe

from . import repo_access


def names_sentence(names: list[str]) -> str:
    """ "A", "A and B", "A, B and C"."""
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def safe_next(request: HttpRequest, value: str) -> str:
    return value if url_has_allowed_host_and_scheme(value, {request.get_host()}) else "/"


@require_safe
def sign_in(request: HttpRequest) -> HttpResponse:
    """Where an unauthenticated address lands. The button posts to GitHub's sign-in, where it is
    routed (not in the local modes that sign people in automatically)."""
    if request.user.is_authenticated:
        return HttpResponseRedirect(safe_next(request, request.GET.get("next", "")))
    # Only the projects anyone may see: one whose repository is private is not named here
    names = [p.name for p in repo_access.for_request(request).visible_projects()]
    try:
        github_login_url = reverse("github_login")
    except NoReverseMatch:
        github_login_url = None
    return render(
        request,
        "accounts/sign_in.html",
        {
            "title": "Sign in",
            "projects_sentence": names_sentence(names),
            "github_login_url": github_login_url,
            "next": safe_next(request, request.GET.get("next", "")),
        },
    )


@require_POST
def sign_out(request: HttpRequest) -> HttpResponse:
    """Flushes the session: with it go the person's encrypted GitHub token and their access."""
    logout(request)
    return HttpResponseRedirect("/")
