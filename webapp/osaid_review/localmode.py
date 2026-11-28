"""Local mode: what it is called, and the checks that keep it out of a deployment.

Four local modes, each adding one real thing to the one before:

- offline: invented fixtures, automatic sign-in, a fake driver
- live-read: a personal token (the GitHub CLI's session, or GITHUB_TOKEN) reads real
  repositories and pull requests
- live-runs: the same token also starts real runs
- real-sign-in: the people are real. Sign-in is GitHub's, through App A (the default
  connection), and the data comes through its installations. There is no automatic sign-in and
  no switcher. Runs use the stand-in unless LOCAL_REAL_RUNS is set.
"""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

OFFLINE = "offline"
LIVE_READ = "live-read"
LIVE_RUNS = "live-runs"
REAL_SIGN_IN = "real-sign-in"

# The modes in which the browser is signed in automatically as an invented local person, with
# the switcher in the footer. (Real sign-in is the one local mode that is not.)
AUTO_SIGN_IN_MODES = (OFFLINE, LIVE_READ, LIVE_RUNS)

# Shown on every page in local mode, so a screenshot is never mistaken for the deployed tool
LABELS = {
    OFFLINE: "Local: offline fixtures",
    LIVE_READ: "Local: live read",
    LIVE_RUNS: "Local: live runs — starts real runs on real machines",
    REAL_SIGN_IN: "Local: real GitHub sign-in",
}
REAL_SIGN_IN_RUNS_LABEL = "Local: real GitHub sign-in — starts real runs on real machines"

# Each mode keeps its database and reports in its own folder under data/, so invented pull
# requests and demo runs never mix with real ones, and changing mode needs no setting. Offline
# keeps data/ itself. DATA_DIR, when set, wins.
DATA_SUBDIRS = {
    OFFLINE: "",
    LIVE_READ: "live-read",
    LIVE_RUNS: "live-runs",
    REAL_SIGN_IN: "real-sign-in",
}

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
SQLITE_ENGINE = "django.db.backends.sqlite3"


def connection_env_prefix(name: str) -> str:
    """The start of the environment variables of the connection called `name`:
    CONN_<NAME>_ with the name upper-cased and "-" written "_"."""
    return f"CONN_{name.upper().replace('-', '_')}_"


def default_connection_name(config_path: Path) -> str | None:
    """The name of the config's default connection, read without loading the registry (this runs
    while settings load). None when the file cannot be read or names no default."""
    try:
        data = tomllib.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    connections = data.get("connections")
    if not isinstance(connections, dict):
        return None
    for name, body in connections.items():
        if isinstance(body, dict) and body.get("default") is True:
            return str(name)
    return None


def app_a_missing(environ: Mapping[str, str], default_name: str | None) -> list[str]:
    """The names (never the values) of App A's variables that are not set."""
    needed = ["GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET"]
    if default_name is None:
        return [*needed, "CONN_<DEFAULT>_APP_ID", "CONN_<DEFAULT>_PRIVATE_KEY"]
    prefix = connection_env_prefix(default_name)
    needed += [f"{prefix}APP_ID", f"{prefix}PRIVATE_KEY"]
    return [name for name in needed if not (environ.get(name) or "").strip()]


GITHUB_AUTH_CHOICES = ("", "gh")  # LOCAL_GITHUB_AUTH: gh reads with the GitHub CLI's session


def mode_from_env(
    github_token: str, real_runs: bool, real_sign_in: bool = False, gh_session: bool = False
) -> str:
    """Real sign-in, when asked for, wins. Otherwise a personal token (GITHUB_TOKEN, or the
    GitHub CLI's session when `gh_session`) turns on live reads, and the token and
    LOCAL_REAL_RUNS together turn on real runs."""
    if real_sign_in:
        return REAL_SIGN_IN
    if not github_token and not gh_session:
        return OFFLINE
    return LIVE_RUNS if real_runs else LIVE_READ


def data_dir_for(mode: str, data: Path) -> Path:
    """The folder a local mode keeps its database and reports in, inside `data`."""
    return data / DATA_SUBDIRS[mode]


def label_for(mode: str, real_runs: bool = False) -> str:
    """The strip's text. Real sign-in that also starts real runs says so."""
    if mode == REAL_SIGN_IN and real_runs:
        return REAL_SIGN_IN_RUNS_LABEL
    return LABELS[mode]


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
