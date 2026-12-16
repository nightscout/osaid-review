"""Start-up checks for a deployment: everything GitHub needs must be configured before the first
request, so a missing credential stops the process with a message, not a request with a 500.

The messages name environment variables and never show a value.
"""

import os

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from github import apps
from registry import get_registry

from . import session_token


def problems() -> list[str]:
    """What is missing or malformed, one sentence each. Empty when all is well."""
    found: list[str] = []
    registry = get_registry()
    for connection in registry.connections:
        if connection.comments:
            # The bot App is optional: without it nothing is posted, and each place a comment is
            # asked for says so. Half set up is a mistake, though.
            missing = apps.missing_variables(connection.name)
            if len(missing) == 1:
                found.append(f"the connection {connection.name!r} needs {missing[0]}")
            elif not missing:
                try:
                    apps.credentials(connection.name)
                except ImproperlyConfigured as error:
                    found.append(str(error).rstrip("."))
            continue
        missing = apps.missing_variables(connection.name, installation=not connection.default)
        if missing:
            found.append(
                f"the connection {connection.name!r} needs {', '.join(missing)}"
                + (
                    ""
                    if connection.default
                    else " (a connection that starts runs has one installation)"
                )
            )
            continue
        try:
            apps.credentials(connection.name)
        except ImproperlyConfigured as error:
            found.append(str(error).rstrip("."))
    default = registry.default_connection.name
    needed = ["GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET", "GITHUB_APP_SLUG"]
    unset = [name for name in needed if not (os.environ.get(name) or "").strip()]
    if unset:
        found.append(f"the default connection {default!r} needs {', '.join(unset)}")
    try:
        session_token.fernet()
    except ImproperlyConfigured as error:
        found.append(str(error).rstrip("."))
    return found


def verify() -> None:
    """Stop start-up if a deployment is not fully configured. Local modes and tests (which
    set GITHUB_STARTUP_CHECKS off) have nothing to verify."""
    if settings.LOCAL_MODE or not settings.GITHUB_STARTUP_CHECKS:
        return
    found = problems()
    if found:
        raise ImproperlyConfigured("osaid-review cannot start: " + "; ".join(found) + ".")
