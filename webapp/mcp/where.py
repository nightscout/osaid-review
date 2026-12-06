"""The addresses the MCP server and its authorization server go by, from the request's own origin
(ALLOWED_HOSTS decides which origins there are; behind the platform's proxy the scheme comes from
X-Forwarded-Proto, SECURE_PROXY_SSL_HEADER). A token is issued for the MCP endpoint of the origin
it was asked at, and is good at that one only."""

from django.http import HttpRequest

MCP_PATH = "/mcp"
RESOURCE_METADATA = "/.well-known/oauth-protected-resource"
SERVER_METADATA = "/.well-known/oauth-authorization-server"
AUTHORIZE = "/oauth/authorize"
TOKEN = "/oauth/token"  # noqa: S105  (a path)
REGISTER = "/oauth/register"
REVOKE = "/oauth/revoke"

# Open to everyone, as the specifications need: no session, no sign-in, no CSRF
OPEN_PATHS = frozenset({TOKEN, REGISTER, REVOKE})
OPEN_PREFIX = "/.well-known/"


def origin(request: HttpRequest) -> str:
    """ "https://review.example.org": the issuer."""
    return request.build_absolute_uri("/").rstrip("/")


def resource(request: HttpRequest) -> str:
    """The MCP endpoint's canonical address: the resource every token is bound to."""
    return origin(request) + MCP_PATH


def resource_metadata(request: HttpRequest) -> str:
    return origin(request) + RESOURCE_METADATA + MCP_PATH


def same_resource(given: str, request: HttpRequest) -> bool:
    """Whether a `resource` parameter names our MCP endpoint (scheme and host in any case, with or
    without a trailing slash, as RFC 8707 clients may send it)."""
    if not given:
        return False
    canonical = resource(request)
    scheme, sep, rest = given.partition("://")
    if not sep:
        return False
    host, slash, path = rest.partition("/")
    normal = f"{scheme.lower()}://{host.lower()}{slash}{path}".rstrip("/")
    return normal == canonical


def is_open(path: str) -> bool:
    return path in OPEN_PATHS or path.startswith(OPEN_PREFIX)
