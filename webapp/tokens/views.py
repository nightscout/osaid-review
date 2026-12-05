"""The API tokens page: make, list and revoke your own. A browser session's only, with CSRF, like
every page: a token cannot reach it (tokens are read under /api/ alone), so a token can neither
make another nor revoke one."""

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from registry.describe import docs_url
from runs.models import AuditEvent

from . import issue, oauth
from .models import MCP_REFRESH, PERSONAL, SCOPES, WRITE, ApiToken


def _page(request: HttpRequest, *, made=None, secret="", error="", form=None, status=200):
    tokens = ApiToken.objects.filter(user=request.user, kind=PERSONAL)
    return render(
        request,
        "tokens/list.html",
        {
            "title": "API tokens",
            "tokens": tokens,
            "connections": oauth.connections(request.user),
            "made": made,
            "secret": secret,
            "error": error,
            "form": form or {"name": "", "days": issue.DEFAULT_DAYS, "scope": WRITE},
            "expiry_days": issue.EXPIRY_DAYS,
            "scopes": SCOPES,
            "name_max": issue.NAME_MAX,
            "api_docs": docs_url("api.md"),
        },
        status=status,
    )


def _audit(request: HttpRequest, action: str, token: ApiToken, detail: str) -> None:
    AuditEvent.objects.create(
        action=action,
        login=request.user.get_username(),
        inputs={"token": token.pk, "prefix": token.prefix, "scope": token.scope},
        detail=detail,
    )


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def tokens(request: HttpRequest) -> HttpResponse:
    """GET lists your tokens. POST makes one and shows it, this once: the page that answers the
    POST is the only place its secret ever appears, and it is not kept."""
    if request.method != "POST":
        return _page(request)
    form = {
        "name": str(request.POST.get("name", ""))[: issue.NAME_MAX + 1],
        "days": request.POST.get("days", ""),
        "scope": str(request.POST.get("scope", "")),
    }
    try:
        days = int(form["days"])
        token, secret = issue.make(request.user, form["name"], days, form["scope"])
    except ValueError as error:
        message = str(error) if str(error).startswith("A ") else "A life in days."
        return _page(request, error=message, form=form, status=400)
    _audit(
        request,
        AuditEvent.TOKEN_CREATED,
        token,
        f"Made the API token {token.name!r} ({token.scope_label.lower()}, "
        f"until {token.expires_at:%Y-%m-%d}).",
    )
    return _page(request, made=token, secret=secret)


@require_POST
def disconnect(request: HttpRequest, grant: str) -> HttpResponse:
    """Disconnect one of your MCP clients: every token of that connection ends now."""
    found = ApiToken.objects.filter(user=request.user, kind=MCP_REFRESH, grant=grant).first()
    if found is None:
        raise Http404("No such connection.")
    if oauth.revoke_grant(grant):
        AuditEvent.objects.create(
            action=AuditEvent.MCP_REVOKED,
            login=request.user.get_username(),
            inputs={"client_id": found.client.client_id[:200] if found.client else ""},
            detail=f"Disconnected the MCP client {found.name!r}.",
        )
    return HttpResponseRedirect(reverse("api_tokens"))


@require_POST
def revoke(request: HttpRequest, token_id: int) -> HttpResponse:
    """Revoke one of your own tokens. Anyone else's is not found."""
    token = get_object_or_404(ApiToken, pk=token_id, kind=PERSONAL)
    if token.user_id != request.user.pk:
        raise Http404("No such token.")
    if issue.revoke(token):
        _audit(request, AuditEvent.TOKEN_REVOKED, token, f"Revoked the API token {token.name!r}.")
    return HttpResponseRedirect(reverse("api_tokens"))
