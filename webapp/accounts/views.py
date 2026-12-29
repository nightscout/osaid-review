from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe


def safe_next(request: HttpRequest, value: str) -> str:
    return value if url_has_allowed_host_and_scheme(value, {request.get_host()}) else "/"


@require_safe
def favicon(request: HttpRequest) -> HttpResponse:
    """For what asks for /favicon.ico rather than reading a page's icon link: reports, JSON and
    error pages."""
    return HttpResponseRedirect(static("img/favicon-32.png"))


@require_safe
def sign_in(request: HttpRequest) -> HttpResponse:
    """Where an unauthenticated address lands. The button posts to GitHub's sign-in, where it is
    routed (not in the local modes that sign people in automatically)."""
    if request.user.is_authenticated:
        return HttpResponseRedirect(safe_next(request, request.GET.get("next", "")))
    try:
        github_login_url = reverse("github_login")
    except NoReverseMatch:
        github_login_url = None
    return render(
        request,
        "accounts/sign_in.html",
        {
            "title": "Sign in",
            "github_login_url": github_login_url,
            "next": safe_next(request, request.GET.get("next", "")),
        },
    )


@never_cache
@require_safe
def signing_in(request: HttpRequest) -> HttpResponse:
    """GitHub's redirect after sign-in. Checking the person's access takes seconds, so this page
    shows at once and passes GitHub's answer on unchanged to the callback that does the work."""
    query = request.META.get("QUERY_STRING", "")
    finish = reverse("github_callback_finish") + (f"?{query}" if query else "")
    return render(request, "accounts/signing_in.html", {"title": "Signing in", "finish": finish})


@require_POST
def sign_out(request: HttpRequest) -> HttpResponse:
    """Flushes the session: with it go the person's encrypted GitHub token and their access."""
    logout(request)
    return HttpResponseRedirect("/")
