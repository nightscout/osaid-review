"""GitHub, behind one interface (see gateway.py).

`get_gateway()` is the only way the rest of the app reaches GitHub. Local mode uses invented
fixtures with no network. The App-backed gateway arrives with real sign-in.
"""

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .gateway import (
    CannotCheck,
    Gateway,
    GitHubError,
    GitHubUnavailable,
    NotFound,
    PullInfo,
    PullPage,
    RepoInfo,
)

__all__ = [
    "CannotCheck",
    "Gateway",
    "GitHubError",
    "GitHubUnavailable",
    "NotFound",
    "PullInfo",
    "PullPage",
    "RepoInfo",
    "get_gateway",
    "set_gateway",
]

_override: Gateway | None = None
_local: dict[tuple[Path, Path], Gateway] = {}


def set_gateway(gateway: Gateway | None) -> Gateway | None:
    """Replace the gateway (None: back to the one the settings call for). Returns the one it
    replaced. For tests; see github.testing."""
    global _override
    previous, _override = _override, gateway
    return previous


def _fixture_gateway() -> Gateway:
    from accounts.local_users import load_local_users

    from .fixtures import FixtureGateway, Identity

    key = (Path(settings.GITHUB_FIXTURES_FILE), Path(settings.LOCAL_USERS_FILE))
    if key not in _local:
        identities = {
            user.login: Identity(teams=set(user.teams), permissions=dict(user.permissions))
            for user in load_local_users()
        }
        _local[key] = FixtureGateway.from_path(key[0], identities)
    return _local[key]


def get_gateway() -> Gateway:
    if _override is not None:
        return _override
    if settings.LOCAL_MODE:
        # Live read (a personal token) arrives in a later milestone; until then every local
        # mode reads the fixtures.
        return _fixture_gateway()
    raise ImproperlyConfigured("no GitHub gateway configured")
