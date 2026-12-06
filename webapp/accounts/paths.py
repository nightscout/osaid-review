"""Paths that no sign-in gate applies to."""

HEALTHZ = "/healthz"
STATIC_PREFIX = "/static/"
# Open to the real gate only, so a person can sign in and out
SIGN_IN_PREFIX = "/accounts/"


def is_always_open(path: str) -> bool:
    """The health check and static files are open to everyone, in every mode, and so are the
    OAuth metadata, token, registration and revocation endpoints MCP clients call without a
    session (mcp.where; the authorize endpoint is behind the gate like any page)."""
    from mcp.where import is_open

    return path == HEALTHZ or path.startswith(STATIC_PREFIX) or is_open(path)


# The JSON API: the gate answers there in JSON rather than with a redirect or a page
API_PREFIX = "/api/"
