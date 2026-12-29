"""Local development: SQLite file, DEBUG, automatic sign-in, a user switcher.

manage.py uses this when no database is configured (no DATABASE_URL, no .env). Any variable
already set in the environment wins over these defaults. It refuses to load unless DEBUG is on,
every database is SQLite and ALLOWED_HOSTS is localhost only, plus any names LOCAL_LAN_HOSTS
opens to the local network (./run_local_gh.sh then listens on every interface; anyone who can reach
it is signed in as the local user, so name only a network you trust).

Local mode, from the environment:
  offline    nothing set (./run_local_testdata.sh): invented fixtures, and a stand-in driver that
             fakes every run (the one mode that fakes anything)
  live-read  LOCAL_GITHUB_AUTH=gh (./run_local_gh.sh), reading with the GitHub CLI's session, or
             GITHUB_TOKEN set (a personal token): real repositories and pull requests, and
             starting a test starts a real run on real machines with that token
  real-sign-in  LOCAL_REAL_SIGNIN=1 and App A's credentials (GITHUB_APP_CLIENT_ID,
             GITHUB_APP_CLIENT_SECRET, CONN_<DEFAULT>_APP_ID, CONN_<DEFAULT>_PRIVATE_KEY): people
             sign in with GitHub on http://localhost:8000, with no automatic sign-in and no
             switcher. Starting a test starts a real run.

Each mode keeps its database and reports in its own folder: data/ offline, data/live-read/ and
data/real-sign-in/ (localmode.DATA_SUBDIRS). DATA_DIR, when set, wins.
"""

import base64
import hashlib
import os
from pathlib import Path

import environ

_LOCAL_ENV = {
    "SECRET_KEY": "local-only-not-a-secret",
    "DEBUG": "true",
    "ALLOWED_HOSTS": "localhost,127.0.0.1",
}
for _name, _value in _LOCAL_ENV.items():
    os.environ.setdefault(_name, _value)

from django.core.exceptions import ImproperlyConfigured  # noqa: E402

from .localmode import (  # noqa: E402
    GITHUB_AUTH_CHOICES,
    REAL_SIGN_IN,
    app_a_missing,
    assert_local_safe,
    data_dir_for,
    default_connection_name,
    lan_hosts,
    mode_from_env,
)

# The mode is read before the base settings load, because they place the database in DATA_DIR.
# They read .env as well; reading it first here only changes the order. Both .env and data/ are at
# the repository's top, beside manage.py (settings.REPO_DIR).
_REPO_DIR = Path(__file__).resolve().parent.parent.parent
environ.Env.read_env(_REPO_DIR / ".env")
_env = environ.Env()
_github_token = _env.str("GITHUB_TOKEN", default="")
_github_auth = _env.str("LOCAL_GITHUB_AUTH", default="").strip().lower()
if _github_auth not in GITHUB_AUTH_CHOICES:
    raise ImproperlyConfigured("LOCAL_GITHUB_AUTH takes gh (the GitHub CLI's session) or nothing.")
_real_signin = _env.bool("LOCAL_REAL_SIGNIN", default=False)
_mode = mode_from_env(_github_token, _real_signin, gh_session=_github_auth == "gh")
os.environ.setdefault("DATA_DIR", str(data_dir_for(_mode, _REPO_DIR / "data")))

from .settings import *  # noqa: E402

# Never written to a file or a log; read from the environment only. Read through
# github.personal, which takes the GitHub CLI's session instead when LOCAL_GITHUB_AUTH is gh.
GITHUB_TOKEN = _github_token
# Invented pull requests in every state, beside fixtures/github.toml (read only where GitHub is
# not: the offline mode)
GITHUB_DEMO_FIXTURES_FILE = BASE_DIR / "fixtures" / "github_demo.toml"
LOCAL_GITHUB_AUTH = _github_auth
# Tests on this computer (a runner with the local_process driver) are offered unless LOCAL_RUNS=0.
# Over offline fixtures the stand-in runs them, as it runs everything else there; over real data
# they run for real.
LOCAL_RUNS = _env.bool("LOCAL_RUNS", default=True)
LOCAL_REAL_SIGNIN = _real_signin
if LOCAL_REAL_SIGNIN:
    # Asked for, so a missing credential is an error and not a quiet fall back to invented people
    _missing = app_a_missing(os.environ, default_connection_name(PROJECTS_CONFIG))
    if _missing:
        raise ImproperlyConfigured(
            f"LOCAL_REAL_SIGNIN needs App A's credentials; not set: {', '.join(_missing)}."
        )
LOCAL_MODE = _mode
# Names this computer is opened to the local network under, added to ALLOWED_HOSTS; empty unless
# asked for (LOCAL_LAN_HOSTS=192.168.4.20,my-mac.local)
LOCAL_LAN_HOSTS = lan_hosts(_env.str("LOCAL_LAN_HOSTS", default=""))
ALLOWED_HOSTS = [*ALLOWED_HOSTS, *sorted(LOCAL_LAN_HOSTS - set(ALLOWED_HOSTS))]

assert_local_safe(DEBUG, DATABASES, ALLOWED_HOSTS, LOCAL_LAN_HOSTS)
DATA_DIR.mkdir(parents=True, exist_ok=True)
GITHUB_STARTUP_CHECKS = False  # local modes have nothing to verify at start-up
# runserver serves webapp/static/ itself; whitenoise is for a deployment's collected files
MIDDLEWARE = [m for m in MIDDLEWARE if not m.startswith("whitenoise.")]

# Local only: when no key is given, one is derived from the (not secret) local SECRET_KEY
if not SESSION_TOKEN_KEY:
    SESSION_TOKEN_KEY = base64.urlsafe_b64encode(
        hashlib.sha256(b"osaid-review local session token key:" + SECRET_KEY.encode()).digest()
    ).decode()

if LOCAL_MODE != REAL_SIGN_IN:
    # Signs every request in as the selected local user, in front of the real gate, which then
    # runs locally as it does anywhere else. Real sign-in has no such thing: GitHub signs people in.
    _gate = MIDDLEWARE.index("accounts.middleware.GateMiddleware")
    MIDDLEWARE.insert(_gate, "accounts.local.LocalAutoLoginMiddleware")
