"""Local development: SQLite file, DEBUG, automatic sign-in, a user switcher.

manage.py uses this when no database is configured (no DATABASE_URL, no .env). Any variable
already set in the environment wins over these defaults. It refuses to load unless DEBUG is on,
every database is SQLite and ALLOWED_HOSTS is localhost only.

Local mode, from the environment:
  offline    nothing set: invented fixtures, a fake driver
  live-read  GITHUB_TOKEN set (a personal token): real repositories and pull requests
  live-runs  also LOCAL_REAL_RUNS=1: starts real runs on real machines
  real-sign-in  LOCAL_REAL_SIGNIN=1 and App A's credentials (GITHUB_APP_CLIENT_ID,
             GITHUB_APP_CLIENT_SECRET, CONN_<DEFAULT>_APP_ID, CONN_<DEFAULT>_PRIVATE_KEY): people
             sign in with GitHub on http://localhost:8000, with no automatic sign-in and no
             switcher. Runs use the stand-in unless LOCAL_REAL_RUNS=1.
"""

import base64
import hashlib
import os

_LOCAL_ENV = {
    "SECRET_KEY": "local-only-not-a-secret",
    "DEBUG": "true",
    "ALLOWED_HOSTS": "localhost,127.0.0.1",
}
for _name, _value in _LOCAL_ENV.items():
    os.environ.setdefault(_name, _value)

from django.core.exceptions import ImproperlyConfigured  # noqa: E402

from .localmode import (  # noqa: E402
    REAL_SIGN_IN,
    app_a_missing,
    assert_local_safe,
    default_connection_name,
    mode_from_env,
)
from .settings import *  # noqa: E402

# Never written to a file or a log; read from the environment only
GITHUB_TOKEN = env.str("GITHUB_TOKEN", default="")
LOCAL_REAL_RUNS = env.bool("LOCAL_REAL_RUNS", default=False)
LOCAL_REAL_SIGNIN = env.bool("LOCAL_REAL_SIGNIN", default=False)
if LOCAL_REAL_SIGNIN:
    # Asked for, so a missing credential is an error and not a quiet fall back to invented people
    _missing = app_a_missing(os.environ, default_connection_name(PROJECTS_CONFIG))
    if _missing:
        raise ImproperlyConfigured(
            f"LOCAL_REAL_SIGNIN needs App A's credentials; not set: {', '.join(_missing)}."
        )
LOCAL_MODE = mode_from_env(GITHUB_TOKEN, LOCAL_REAL_RUNS, LOCAL_REAL_SIGNIN)

assert_local_safe(DEBUG, DATABASES, ALLOWED_HOSTS)
DATA_DIR.mkdir(parents=True, exist_ok=True)
GITHUB_STARTUP_CHECKS = False  # local modes have nothing to verify at start-up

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
