"""Paths that no sign-in gate applies to."""

HEALTHZ = "/healthz"
STATIC_PREFIX = "/static/"
# Open to the real gate only, so a person can sign in and out
SIGN_IN_PREFIX = "/accounts/"


def is_always_open(path: str) -> bool:
    """The health check and static files are open to everyone, in every mode."""
    return path == HEALTHZ or path.startswith(STATIC_PREFIX)


# The JSON API: the gate answers there in JSON rather than with a redirect or a page
API_PREFIX = "/api/"
