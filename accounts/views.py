from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST, require_safe

from registry import get_registry


def names_sentence(names: list[str]) -> str:
    """ "A", "A and B", "A, B and C"."""
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def safe_next(request: HttpRequest, value: str) -> str:
    return value if url_has_allowed_host_and_scheme(value, {request.get_host()}) else "/"


@require_safe
def sign_in(request: HttpRequest) -> HttpResponse:
    """Where an unauthenticated address lands. The button is inert until real sign-in exists."""
    if request.user.is_authenticated:
        return HttpResponseRedirect(safe_next(request, request.GET.get("next", "")))
    names = [p.name for p in get_registry().projects]
    return render(
        request,
        "accounts/sign_in.html",
        {"title": "Sign in", "projects_sentence": names_sentence(names)},
    )


@require_POST
def sign_out(request: HttpRequest) -> HttpResponse:
    logout(request)
    return HttpResponseRedirect("/")
