"""The authorization server MCP clients use, on this site.

- Metadata: the MCP endpoint's (RFC 9728) and the authorization server's (RFC 8414). Both open,
  and readable from any origin (CORS), as they hold nothing secret.
- /oauth/authorize: behind the usual gate, so the person has signed in with GitHub and passes a
  project's rule. A client that is not known, or a redirect URI that is not one of its own, is
  refused on our own page (never redirected to). Anything else wrong goes back to the client's
  redirect URI with an error, the `state` and our `iss` (RFC 9207). PKCE S256 is required; the
  resource, when given, must be our MCP endpoint (RFC 8707). Then a consent page names the client,
  where it will send the person back, and what it may do; its POST (with CSRF) checks all of it
  again before it issues a code.
- /oauth/token, /oauth/register, /oauth/revoke: open, without CSRF (no cookie is read), as public
  clients call them. See tokens.oauth for the codes and tokens, mcp.clients for registration.

GitHub is how the person signs in, as on every page, with the scopes GitHub sign-in already asks
for (none: a GitHub App's user token). Nothing here hands a GitHub token to a client, or takes one.
"""

import json
from urllib.parse import urlencode, urlsplit

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from osaid_review import csp
from runs.models import AuditEvent
from tokens import oauth
from tokens.models import READ, WRITE, OAuthClient
from tokens.oauth import Invalid

from . import clients, where

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _open(response: HttpResponse) -> HttpResponse:
    """Readable from any origin: nothing these answer depends on a cookie."""
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Headers"] = "Authorization, Content-Type, MCP-Protocol-Version"
    response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


def _preflight(request: HttpRequest) -> HttpResponse | None:
    return _open(HttpResponse(status=204)) if request.method == "OPTIONS" else None


# ---------------------------------------------------------------- metadata


@require_http_methods(["GET", "HEAD", "OPTIONS"])
def resource_metadata(request: HttpRequest) -> HttpResponse:
    """RFC 9728, at /.well-known/oauth-protected-resource and .../mcp."""
    return _preflight(request) or _open(
        JsonResponse(
            {
                "resource": where.resource(request),
                "authorization_servers": [where.origin(request)],
                "scopes_supported": list(oauth.SCOPES_SUPPORTED),
                "bearer_methods_supported": ["header"],
                "resource_name": "osaid-review",
            }
        )
    )


@require_http_methods(["GET", "HEAD", "OPTIONS"])
def server_metadata(request: HttpRequest) -> HttpResponse:
    """RFC 8414, at /.well-known/oauth-authorization-server."""
    base = where.origin(request)
    return _preflight(request) or _open(
        JsonResponse(
            {
                "issuer": base,
                "authorization_endpoint": base + where.AUTHORIZE,
                "token_endpoint": base + where.TOKEN,
                "registration_endpoint": base + where.REGISTER,
                "revocation_endpoint": base + where.REVOKE,
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "revocation_endpoint_auth_methods_supported": ["none"],
                "scopes_supported": list(oauth.SCOPES_SUPPORTED),
                "authorization_response_iss_parameter_supported": True,
                "client_id_metadata_document_supported": True,
            }
        )
    )


# ---------------------------------------------------------------- authorize


class _Stop(Exception):
    """A request that must not go back to the client: shown on our own page."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _back(redirect_uri: str, issuer: str, state: str, **params) -> HttpResponse:
    """To the client's redirect URI, with `state` and our `iss` (RFC 9207)."""
    query = {**params, "iss": issuer}
    if state:
        query["state"] = state
    joiner = "&" if urlsplit(redirect_uri).query else "?"
    return HttpResponseRedirect(redirect_uri + joiner + urlencode(query))


def _asked(request: HttpRequest, data) -> dict:
    """The authorization request, checked. _Stop for what must not redirect; Invalid (with the
    redirect URI known good) for what goes back to the client."""
    try:
        client = clients.for_authorize(str(data.get("client_id", "")))
    except Invalid as error:
        raise _Stop(error.description) from None
    redirect_uri = str(data.get("redirect_uri", ""))
    if not redirect_uri or not clients.matches(client.redirect_uris, redirect_uri):
        raise _Stop("The redirect address is not one this client registered.")
    asked = {
        "client": client,
        "redirect_uri": redirect_uri,
        "state": str(data.get("state", ""))[:500],
    }
    if data.get("response_type") != "code":
        raise Invalid("unsupported_response_type", "Only response_type=code is supported.")
    challenge = str(data.get("code_challenge", ""))
    if data.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        raise Invalid("invalid_request", "PKCE with code_challenge_method=S256 is required.")
    resource = str(data.get("resource", "") or where.resource(request))
    if not where.same_resource(resource, request):
        raise Invalid("invalid_target", "The resource is not this MCP server.")
    asked |= {
        "code_challenge": challenge,
        "resource": where.resource(request),
        "scope": oauth.scope_of(str(data.get("scope", ""))),
        "scope_asked": str(data.get("scope", "")),
    }
    return asked


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def authorize(request: HttpRequest) -> HttpResponse:
    data = request.POST if request.method == "POST" else request.GET
    issuer = where.origin(request)
    try:
        asked = _asked(request, data)
    except _Stop as stop:
        return render(
            request,
            "mcp/refused.html",
            {"title": "Connect an app", "message": stop.message},
            status=400,
        )
    except Invalid as error:
        # the client and its redirect URI were good, or _asked would have stopped
        return _back(
            str(data.get("redirect_uri")),
            issuer,
            str(data.get("state", ""))[:500],
            error=error.error,
            error_description=error.description,
        )
    client: OAuthClient = asked["client"]
    if request.method != "POST":
        return _consent(request, asked)
    if data.get("decision") != "allow":
        return _back(asked["redirect_uri"], issuer, asked["state"], error="access_denied")
    # the person may give less than was asked (no writes), never more
    scope = WRITE if asked["scope"] == WRITE and data.get("write") == "1" else READ
    code = oauth.make_code(
        client=client,
        user=request.user,
        redirect_uri=asked["redirect_uri"],
        code_challenge=asked["code_challenge"],
        resource=asked["resource"],
        scope=scope,
    )
    AuditEvent.objects.create(
        action=AuditEvent.MCP_CONNECTED,
        login=request.user.get_username(),
        inputs={"client_id": client.client_id[:200], "scope": scope},
        detail=f"Connected the MCP client {client.name!r} ({oauth.scope_string(scope)}).",
    )
    return _back(asked["redirect_uri"], issuer, asked["state"], code=code)


def form_target(redirect_uri: str) -> str:
    """The CSP source for a checked redirect URI: its origin (scheme, host and port). A CSP source
    cannot name an IPv6 address, so for http://[::1] it is http: (this page's form only)."""
    parts = urlsplit(redirect_uri)
    host = parts.hostname or ""
    if ":" in host:
        return "http:"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def _consent(request: HttpRequest, asked: dict) -> HttpResponse:
    client: OAuthClient = asked["client"]
    host = urlsplit(asked["redirect_uri"]).hostname
    carried = {
        key: request.GET.get(key, "")
        for key in (
            "response_type",
            "client_id",
            "redirect_uri",
            "code_challenge",
            "code_challenge_method",
            "state",
            "scope",
            "resource",
        )
    }
    response = render(
        request,
        "mcp/consent.html",
        {
            "title": "Connect an app",
            "client": client,
            "redirect_host": host,
            "local_redirect": clients.is_local(asked["redirect_uri"]),
            "write": asked["scope"] == WRITE,
            "carried": carried,
        },
    )
    # The form's answer is a redirect to the app's own address. Browsers check a form's redirects
    # against form-action as well, so without this one target the redirect is blocked and the
    # page just stays open (the app never hears back).
    response["Content-Security-Policy"] = csp.policy(
        form_action=(form_target(asked["redirect_uri"]),)
    )
    return response


# ---------------------------------------------------------------- token, register, revoke


def _oauth_error(error: Invalid) -> JsonResponse:
    status = 401 if error.error == "invalid_client" else 400
    if error.error == "temporarily_unavailable":
        status = 429
    response = JsonResponse(
        {"error": error.error, "error_description": error.description}, status=status
    )
    for name, value in NO_STORE.items():
        response[name] = value
    return _open(response)


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def token(request: HttpRequest) -> HttpResponse:
    if preflight := _preflight(request):
        return preflight
    data = request.POST
    try:
        client = clients.known(str(data.get("client_id", "")))
        grant = data.get("grant_type")
        resource = str(data.get("resource", ""))
        if resource and not where.same_resource(resource, request):
            raise Invalid("invalid_target", "The resource is not this MCP server.")
        resource = where.resource(request) if resource else ""
        if grant == "authorization_code":
            answer = oauth.exchange_code(
                code=str(data.get("code", "")),
                client=client,
                redirect_uri=str(data.get("redirect_uri", "")),
                verifier=str(data.get("code_verifier", "")),
                resource=resource,
            )
        elif grant == "refresh_token":
            answer = oauth.refresh(
                secret=str(data.get("refresh_token", "")),
                client=client,
                resource=resource,
                scope=str(data.get("scope", "")),
            )
        else:
            raise Invalid("unsupported_grant_type", "authorization_code or refresh_token.")
    except Invalid as error:
        return _oauth_error(error)
    response = JsonResponse(answer)
    for name, value in NO_STORE.items():
        response[name] = value
    return _open(response)


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def register(request: HttpRequest) -> HttpResponse:
    if preflight := _preflight(request):
        return preflight
    try:
        metadata = json.loads(request.body or b"{}")
    except ValueError:
        return _oauth_error(Invalid("invalid_client_metadata", "The body must be JSON."))
    try:
        client = clients.register(metadata, request.META.get("REMOTE_ADDR", ""))
    except Invalid as error:
        return _oauth_error(error)
    return _open(
        JsonResponse(
            {
                "client_id": client.client_id,
                "client_id_issued_at": int(client.created_at.timestamp()),
                "client_name": client.name,
                "redirect_uris": client.redirect_uris,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
            status=201,
        )
    )


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def revoke(request: HttpRequest) -> HttpResponse:
    """RFC 7009: revokes the whole connection the token belongs to. Always 200."""
    if preflight := _preflight(request):
        return preflight
    client = OAuthClient.objects.filter(client_id=str(request.POST.get("client_id", ""))).first()
    oauth.revoke_secret(str(request.POST.get("token", "")), client)
    return _open(HttpResponse(status=200))
