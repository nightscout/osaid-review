"""The invented users of local mode, read from config/local_users.toml."""

import re
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from github.gateway import PERMISSION_LEVELS

TEAM = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class LocalUser:
    """An invented person and the facts GitHub would give about them."""

    login: str
    note: str
    teams: tuple[str, ...] = ()
    permissions: dict[str, str] = field(default_factory=dict)


def _user(path: Path, row: dict) -> LocalUser:
    login = str(row["login"])
    teams = tuple(row.get("teams", []))
    for team in teams:
        if not TEAM.fullmatch(team):
            raise ImproperlyConfigured(f'{path}: {login}: team "{team}" must look like org/slug.')
    permissions = dict(row.get("permissions", {}))
    for level in permissions.values():
        if level not in PERMISSION_LEVELS or level == "none":
            raise ImproperlyConfigured(f'{path}: {login}: "{level}" is not a permission level.')
    return LocalUser(login, str(row.get("note", "")), teams, permissions)


@cache
def _read(path: Path) -> tuple[LocalUser, ...]:
    with path.open("rb") as handle:
        rows = tomllib.load(handle).get("users", [])
    users = tuple(_user(path, row) for row in rows)
    if not users:
        raise ImproperlyConfigured(f"{path} defines no users.")
    return users


def load_local_users() -> tuple[LocalUser, ...]:
    return _read(Path(settings.LOCAL_USERS_FILE))


def find_local_user(login: object) -> LocalUser | None:
    return next((user for user in load_local_users() if user.login == login), None)
