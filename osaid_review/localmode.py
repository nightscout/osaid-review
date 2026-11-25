"""Local mode: what it is called, and the checks that keep it out of a deployment."""

from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ImproperlyConfigured

OFFLINE = "offline"
LIVE_READ = "live-read"
LIVE_RUNS = "live-runs"

# Shown on every page in local mode, so a screenshot is never mistaken for the deployed tool
LABELS = {
    OFFLINE: "Local: offline fixtures",
    LIVE_READ: "Local: live read",
    LIVE_RUNS: "Local: live runs — starts real runs on real machines",
}

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
SQLITE_ENGINE = "django.db.backends.sqlite3"


def mode_from_env(github_token: str, real_runs: bool) -> str:
    """A token turns on live reads; the token and LOCAL_REAL_RUNS together turn on real runs."""
    if not github_token:
        return OFFLINE
    return LIVE_RUNS if real_runs else LIVE_READ


def assert_local_safe(
    debug: bool, databases: Mapping[str, Mapping[str, Any]], allowed_hosts: list[str]
) -> None:
    """Refuse local mode unless DEBUG is on, every database is SQLite and hosts are local."""
    if not debug:
        raise ImproperlyConfigured("Local mode needs DEBUG on.")
    engines = {config.get("ENGINE") for config in databases.values()}
    if engines != {SQLITE_ENGINE}:
        raise ImproperlyConfigured("Local mode needs every database to be SQLite.")
    foreign = sorted(set(allowed_hosts) - LOCAL_HOSTS)
    if foreign:
        raise ImproperlyConfigured(
            f"Local mode needs ALLOWED_HOSTS to be localhost only, not {', '.join(foreign)}."
        )
