"""Local development: SQLite file, DEBUG, automatic sign-in, a user switcher.

manage.py uses this when no database is configured (no DATABASE_URL, no .env). Any variable
already set in the environment wins over these defaults. It refuses to load unless DEBUG is on,
every database is SQLite and ALLOWED_HOSTS is localhost only.

Local mode, from the environment:
  offline    nothing set: invented fixtures, a fake driver
  live-read  GITHUB_TOKEN set (a personal token): real repositories and pull requests
  live-runs  also LOCAL_REAL_RUNS=1: starts real runs on real machines
"""

import os

_LOCAL_ENV = {
    "SECRET_KEY": "local-only-not-a-secret",
    "DEBUG": "true",
    "ALLOWED_HOSTS": "localhost,127.0.0.1",
}
for _name, _value in _LOCAL_ENV.items():
    os.environ.setdefault(_name, _value)

from .localmode import assert_local_safe, mode_from_env  # noqa: E402
from .settings import *  # noqa: E402

# Never written to a file or a log; read from the environment only
GITHUB_TOKEN = env.str("GITHUB_TOKEN", default="")
LOCAL_REAL_RUNS = env.bool("LOCAL_REAL_RUNS", default=False)
LOCAL_MODE = mode_from_env(GITHUB_TOKEN, LOCAL_REAL_RUNS)

assert_local_safe(DEBUG, DATABASES, ALLOWED_HOSTS)
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Signs every request in as the selected local user, in front of the real gate, which then
# runs locally as it does anywhere else
_gate = MIDDLEWARE.index("accounts.middleware.GateMiddleware")
MIDDLEWARE.insert(_gate, "accounts.local.LocalAutoLoginMiddleware")
