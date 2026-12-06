"""Local mode: what it is called, and the checks that keep it out of a deployment.

Three local modes:

- offline: invented fixtures, automatic sign-in, and a stand-in driver that fakes every run.
  The only mode in which anything is faked: its pull requests are invented too.
- live-read: a personal token (the GitHub CLI's session, or GITHUB_TOKEN) reads real
  repositories and pull requests, and starting a test starts a real run with the same token,
  through the runner's own driver. (The name is older than that: it is kept because it names
  the mode's data folder, data/live-read/, and is recorded on the runs started in it. A
  separate live-runs mode, switched on by LOCAL_REAL_RUNS, used to be the only one that started
  real runs; it is part of this one now.)
- real-sign-in: the people are real. Sign-in is GitHub's, through App A (the default
  connection), and the data comes through its installations. There is no automatic sign-in and
  no switcher. Starting a test starts a real run.

Wherever the GitHub data is real, a start is real: nothing is faked on a real pull request.
"""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

OFFLINE = "offline"
LIVE_READ = "live-read"
REAL_SIGN_IN = "real-sign-in"

# The modes in which the browser is signed in automatically as an invented local person, with
# the switcher in the footer. (Real sign-in is the one local mode that is not.)
AUTO_SIGN_IN_MODES = (OFFLINE, LIVE_READ)

# The strip across the top of every page marks fake data, so a screenshot of invented pull
# requests and faked runs is never mistaken for the real tool. Only offline has one: the modes
# with real GitHub data (live-read, real-sign-in) show no strip, and neither does a deployment.
LABELS = {
    OFFLINE: "Local: offline fixtures",
}

# Each mode keeps its database and reports in its own folder under data/, so invented pull
# requests and demo runs never mix with real ones, and changing mode needs no setting. Offline
# keeps data/ itself. DATA_DIR, when set, wins.
DATA_SUBDIRS = {
    OFFLINE: "",
    LIVE_READ: "live-read",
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


def mode_from_env(github_token: str, real_sign_in: bool = False, gh_session: bool = False) -> str:
    """Real sign-in, when asked for, wins. Otherwise a personal token (GITHUB_TOKEN, or the
    GitHub CLI's session when `gh_session`) turns on live-read: real data, and real runs."""
    if real_sign_in:
        return REAL_SIGN_IN
    if not github_token and not gh_session:
        return OFFLINE
    return LIVE_READ


def data_dir_for(mode: str, data: Path) -> Path:
    """The folder a local mode keeps its database and reports in, inside `data`."""
    return data / DATA_SUBDIRS[mode]


def lan_hosts(value: str) -> frozenset[str]:
    """LOCAL_LAN_HOSTS, split on commas: the names and addresses this computer is opened to the
    local network under (192.168.4.20, my-mac.local). Each must be named: a wildcard, a leading
    dot (a whole domain) or 0.0.0.0 is refused."""
    hosts = frozenset(host.strip() for host in value.split(",") if host.strip())
    loose = sorted(h for h in hosts if "*" in h or h.startswith(".") or h == "0.0.0.0")  # noqa: S104
    if loose:
        raise ImproperlyConfigured(
            f"LOCAL_LAN_HOSTS takes exact names or addresses, not {', '.join(loose)}."
        )
    return hosts


def assert_local_safe(
    debug: bool,
    databases: Mapping[str, Mapping[str, Any]],
    allowed_hosts: list[str],
    lan: frozenset[str] = frozenset(),
) -> None:
    """Refuse local mode unless DEBUG is on, every database is SQLite and the hosts are local,
    or ones deliberately opened to the network (`lan`, from LOCAL_LAN_HOSTS)."""
    if not debug:
        raise ImproperlyConfigured("Local mode needs DEBUG on.")
    engines = {config.get("ENGINE") for config in databases.values()}
    if engines != {SQLITE_ENGINE}:
        raise ImproperlyConfigured("Local mode needs every database to be SQLite.")
    foreign = sorted(set(allowed_hosts) - LOCAL_HOSTS - lan)
    if foreign:
        raise ImproperlyConfigured(
            f"Local mode needs ALLOWED_HOSTS to be localhost only, not {', '.join(foreign)} "
            "(LOCAL_LAN_HOSTS names any opened to the network)."
        )
