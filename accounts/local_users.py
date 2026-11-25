"""The invented users of local mode, read from config/local_users.toml."""

import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


@dataclass(frozen=True)
class LocalUser:
    login: str
    passes: tuple[str, ...]
    note: str


@cache
def _read(path: Path) -> tuple[LocalUser, ...]:
    with path.open("rb") as handle:
        rows = tomllib.load(handle).get("users", [])
    users = tuple(
        LocalUser(str(row["login"]), tuple(row.get("passes", [])), str(row.get("note", "")))
        for row in rows
    )
    if not users:
        raise ImproperlyConfigured(f"{path} defines no users.")
    return users


def load_local_users() -> tuple[LocalUser, ...]:
    return _read(Path(settings.LOCAL_USERS_FILE))


def find_local_user(login: object) -> LocalUser | None:
    return next((user for user in load_local_users() if user.login == login), None)
