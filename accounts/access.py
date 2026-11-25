"""Who may start tests where. Every view asks here, and only here."""

from django.conf import settings
from django.http import HttpRequest

from registry import get_registry

from .local_users import find_local_user


def start_projects(request: HttpRequest) -> frozenset[str]:
    """The keys of the projects the signed-in person may start tests in.

    For now: in local mode, the projects the invented local user passes (config/local_users.toml);
    elsewhere nobody. Milestone 3 replaces the body with the real access rules.
    """
    if not settings.LOCAL_MODE:
        return frozenset()
    user = find_local_user(request.user.get_username())
    if user is None:
        return frozenset()
    return frozenset(user.passes) & frozenset(get_registry().project_keys)
