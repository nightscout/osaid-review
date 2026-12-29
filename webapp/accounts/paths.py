"""Paths that no sign-in gate applies to."""

HEALTHZ = "/healthz"
STATIC_PREFIX = "/static/"
PUBLIC_PREFIX = "/public/"  # runs of public repositories, by an address nobody can guess
FAVICON = "/favicon.ico"  # asked for by browsers on pages with no icon link of their own
WEBHOOK = "/webhooks/github"  # GitHub signs what it sends (pulls.webhook)
# Open to the real gate only, so a person can sign in and out
SIGN_IN_PREFIX = "/accounts/"


def is_always_open(path: str) -> bool:
    """The health check, static files, /favicon.ico, GitHub's webhook and the public pages of runs
    (publicruns) are open to everyone, in every mode, and so are the OAuth metadata, token,
    registration and revocation endpoints MCP clients call without a session (mcp.where; the
    authorize endpoint is behind the gate like any page)."""
    from mcp.where import is_open

    return (
        path in (HEALTHZ, WEBHOOK, FAVICON)
        or path.startswith((STATIC_PREFIX, PUBLIC_PREFIX))
        or is_open(path)
    )


# The JSON API: the gate answers there in JSON rather than with a redirect or a page
API_PREFIX = "/api/"
