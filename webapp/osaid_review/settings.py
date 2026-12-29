"""Settings read entirely from the environment (see README).

Every value has a default that works on a laptop except SECRET_KEY, which settings_local
supplies. Local mode (automatic sign-in, the user switcher) is switched on only by
settings_local, so here LOCAL_MODE is None.
"""

from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

from .cacheconfig import caches_from_url

# BASE_DIR is webapp/, the Django project: its apps, settings, templates, static files, fixtures and
# config. REPO_DIR is the repository's top, beside manage.py, where .env, data/ and the collected
# static files are kept.
BASE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BASE_DIR.parent

env = environ.Env()
environ.Env.read_env(REPO_DIR / ".env")

# Core
SECRET_KEY = env.str("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
LOCAL_MODE = None

INSTALLED_APPS = [
    # The admin at /admin/, for staff only, signed in with GitHub like everyone else
    # (osaid_review.adminsite, docs/admin.md). It needs messages.
    "osaid_review.apps.AdminConfig",
    "osaid_review.apps.AuthConfig",  # django.contrib.auth
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Sign-in with GitHub only (no local passwords, no signup form): see accounts/adapter.py
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.github",
    # registry before accounts: its start-up loads the shipped drivers and the config, which
    # accounts' start-up checks need
    "registry",
    "accounts",
    "pulls",
    # Each person's tabs over the pull request lists: their order, the hidden ones, their own
    # groups and the tab the home page opens on
    "hometabs",
    "runs",
    "autofill",
    # Background tasks (autofill and agentic review): rows in each type's model, run by a
    # detached manage.py process on the app's own containers
    "tasks",
    "reviews",
    # What manage.py housekeeping learns from GitHub every 6 hours, which the app reads as the truth
    "housekeeping",
    # The JSON API under /api/v1/, behind the same sign-in and gate as the pages, and the
    # personal tokens a script uses it with
    "rest_framework",
    "api",
    "tokens",
    # The MCP server at /mcp, and the OAuth authorization server its clients connect through
    "mcp",
]

REST_FRAMEWORK = {
    # A personal API token (tokens.auth: no CSRF, a script holds no cookie), else the session
    # GitHub sign-in sets (CSRF on writes, as the pages). The gate (accounts.middleware) stands
    # in front of every path under /api/ and has already read the token.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "tokens.auth.BearerAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
        "tokens.auth.TokenScope",
    ],
    # JSON only: no browsable HTML pages, which would bring their own scripts and styles
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_PAGINATION_CLASS": "api.pagination.Pages",
    "EXCEPTION_HANDLER": "api.errors.handle",
}

MIDDLEWARE = [
    # One canonical log line per request: its time and where that went
    "osaid_review.timing.RequestTimingMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Static files from the image, with far-future caching of their hashed names
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",  # the admin's "saved" notices
    "allauth.account.middleware.AccountMiddleware",
    # settings_local puts automatic sign-in in front of this
    "accounts.middleware.GateMiddleware",
    # 404 for a page of a repository (or its project) the person cannot read on GitHub
    "accounts.middleware.RepoAccessMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "osaid_review.csp.ContentSecurityPolicyMiddleware",
]

ROOT_URLCONF = "osaid_review.urls"
WSGI_APPLICATION = "osaid_review.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "osaid_review.templating.TimedTemplates",
        "NAME": "django",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context.local_mode",
                "registry.context.project_bar",
                "hometabs.context.tabs",
            ],
        },
    },
]

# Files: the database and stored files go under one folder. Reports are saved through the
# default storage at reports/<run id>/report.html, so they land in <STORAGE_ROOT>/reports/, or in
# the S3_BUCKET when one is set (a deployment: its disk does not outlive the instance). They are
# only ever served by the app's own gated view, never from a public URL.
DATA_DIR = Path(env.str("DATA_DIR", default=str(REPO_DIR / "data")))
STORAGE_ROOT = Path(env.str("STORAGE_ROOT", default=str(DATA_DIR)))

# SQLite locally and in the tests, PostgreSQL deployed (CI runs the tests on both): the ORM and
# JSONField only, nothing database-specific
DATABASES = {
    "default": env.db_url("DATABASE_URL", default=f"sqlite:///{DATA_DIR / 'local.sqlite3'}")
}
# PostgreSQL: a pool of open connections per process (psycopg_pool, through Django), shared by
# the request threads, the pull request pool's threads and the background sync. Opening one costs
# the deployment's Serverless SQL most of a second; borrowing one from the pool costs nothing but
# the health check. The pool opens on the first query, never in gunicorn's master
# (deploy/gunicorn.conf.py), and a thread gives its connection back when it closes it. Elsewhere
# (SQLite, or DB_POOL=false) a connection is kept for a minute instead of one per request.
_db = DATABASES["default"]
if _db["ENGINE"] == "django.db.backends.postgresql" and env.bool("DB_POOL", default=True):
    _db["CONN_MAX_AGE"] = 0  # the pool keeps them; Django refuses both
    _db.setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN_SIZE", default=1),
        # gunicorn's threads, the pull request pool's 5, the pull request and run syncs, and room
        "max_size": env.int("DB_POOL_MAX_SIZE", default=12),
        "timeout": env.float("DB_POOL_TIMEOUT", default=10.0),  # waiting for a free one
        "max_idle": env.float("DB_POOL_MAX_IDLE", default=300.0),  # an idle one is closed after
    }
else:
    _db["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
# A connection is checked before use: Serverless SQL may have dropped an idle one
_db["CONN_HEALTH_CHECKS"] = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The cache: each process's memory unless CACHE_URL names a shared server, such as
# redis://cache:6379/0 (Django's built-in RedisCache, which needs the `redis` package). It holds
# what GitHub said, never a token: see osaid_review/caching.py and cacheconfig.py.
CACHES = caches_from_url(
    env.str("CACHE_URL", default=""),
    key_prefix=env.str("CACHE_KEY_PREFIX", default="osaid-review"),
)

AUTH_PASSWORD_VALIDATORS = []  # Nobody has a password: sign-in is by GitHub, or automatic locally

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = REPO_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# Reports in a private bucket when S3_BUCKET is set, with the S3_* credentials (django-storages);
# nothing is public and no address is signed for a browser: the gated view reads and serves them.
S3_BUCKET = env.str("S3_BUCKET", default="")
if S3_BUCKET:
    _default_storage = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": S3_BUCKET,
            "endpoint_url": env.str("S3_ENDPOINT_URL", default="https://s3.fr-par.scw.cloud"),
            "region_name": env.str("S3_REGION", default="fr-par"),
            "access_key": env.str("S3_ACCESS_KEY_ID"),
            "secret_key": env.str("S3_SECRET_ACCESS_KEY"),
            "default_acl": None,
            "querystring_auth": True,
            "file_overwrite": True,
        },
    }
else:
    _default_storage = {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(STORAGE_ROOT)},
    }
STORAGES = {
    "default": _default_storage,
    # Hashed names, compressed copies: whitenoise serves them from the image (collectstatic at
    # build). DEBUG serves webapp/static/ itself, as runserver always has.
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

# Security (TLS terminates at the proxy in front of a deployment)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=not DEBUG)
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0 if DEBUG else 31536000)
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# How long a sign-in lasts, and the longest its GitHub token is renewed (accounts.renewal)
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=7 * 24 * 3600)
CSRF_COOKIE_SECURE = not DEBUG
X_FRAME_OPTIONS = "DENY"

# Logs carry a line per problem and nothing from a request's body, headers or cookies: no
# handler here formats the request itself, and nothing mails it to anyone. A line logged while a
# request is worked on ends with its request_id, as its canonical line has it (osaid_review.timing).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"work_tag": {"()": "osaid_review.timing.WorkTag"}},
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s%(work_tag)s"}
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
            "filters": ["work_tag"],
        }
    },
    "root": {"handlers": ["console"], "level": env.str("LOG_LEVEL", default="INFO")},
}

# Prometheus metrics, pushed to Scaleway Cockpit by each gunicorn worker (osaid_review.metrics,
# deploy/gunicorn.conf.py). Unset: nothing is pushed.
COCKPIT_METRICS_PUSH_URL = env.str("COCKPIT_METRICS_PUSH_URL", default="")
COCKPIT_METRICS_TOKEN = env.str("COCKPIT_METRICS_TOKEN", default="")
METRICS_PUSH_SECONDS = env.int("METRICS_PUSH_SECONDS", default=60)

# The files of invented users and invented GitHub data, read only in local mode
LOCAL_USERS_FILE = BASE_DIR / "config" / "local_users.toml"
GITHUB_FIXTURES_FILE = BASE_DIR / "fixtures" / "github.toml"
# Hand-written histories of pull requests, with the images and videos they show in fixtures/media/
GITHUB_PULL_FIXTURES_FILE = BASE_DIR / "fixtures" / "github_pulls.toml"
# More invented pull requests, one for every state (settings_local sets it for the local scripts)
GITHUB_DEMO_FIXTURES_FILE = None

# Sign-in and the access check. A person's access to each project is read from GitHub at sign-in
# and on every housekeeping run, and saved (accounts.access). A sign-in after the first goes by
# what is saved and reads it again in the background (accounts.recheck; "deferred" in the tests).
# Someone it let into no project is asked about again once their answers are this many seconds
# old, and so is whether a fork's owner may use the tool (pulls.lookup).
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
SIGN_IN_RECHECK = "background"
ACCESS_RECHECK_SECONDS = env.int("ACCESS_RECHECK_SECONDS", default=600)

# Sign-in is GitHub's, through App A's user authorization (allauth's GitHub provider): no local
# passwords, no signup form, nothing stored by allauth but who the person is. The tokens
# at rest are the person's own, encrypted: in their session, and in accounts.renewal's table.
AUTHENTICATION_BACKENDS = ["allauth.account.auth_backends.AuthenticationBackend"]
SOCIALACCOUNT_ONLY = True
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_QUERY_EMAIL = False  # no address is asked for, kept or shown
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_ADAPTER = "accounts.adapter.SocialAccountAdapter"
ACCOUNT_ADAPTER = "accounts.adapter.AccountAdapter"
ACCOUNT_SIGNUP_FIELDS = ["username*"]
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_LOGOUT_ON_GET = False  # signing out is a POST with a CSRF token
GITHUB_APP_CLIENT_ID = env.str("GITHUB_APP_CLIENT_ID", default="")
GITHUB_APP_CLIENT_SECRET = env.str("GITHUB_APP_CLIENT_SECRET", default="")
SOCIALACCOUNT_PROVIDERS = {
    "github": {
        "APPS": (
            [{"client_id": GITHUB_APP_CLIENT_ID, "secret": GITHUB_APP_CLIENT_SECRET}]
            if GITHUB_APP_CLIENT_ID and GITHUB_APP_CLIENT_SECRET
            else []
        ),
        "SCOPE": [],  # a GitHub App's user token carries the App's permissions, not scopes
    }
}
# Fernet key (url-safe base64, 32 bytes) that encrypts the person's GitHub token in their
# session. Required outside local mode; settings_local derives one when it is absent.
SESSION_TOKEN_KEY = env.str("SESSION_TOKEN_KEY", default="")
# What a repository's permission rule reads, when the App is not installed on the repository:
# the person's own token (plan 6.3, way 2). Switch off if GitHub reports reduced permissions
# for a GitHub App's user token; the rule then cannot be checked there.
ACCESS_PERMISSION_VIA_USER_TOKEN = env.bool("ACCESS_PERMISSION_VIA_USER_TOKEN", default=True)
# Whether start-up verifies every connection's credentials (accounts/startup.py). Local modes
# and tests have none to verify.
GITHUB_STARTUP_CHECKS = True

# The registry of projects and strategies, and the links its page shows
PROJECTS_CONFIG = Path(
    env.str("PROJECTS_CONFIG", default=str(BASE_DIR / "config" / "projects.toml"))
)
GITHUB_APP_SLUG = env.str("GITHUB_APP_SLUG", default="osaid-review")
# An optional fallback for reading public repositories the App's tokens cannot (plan 7.1): a
# fine-grained token with public read only. Never used for a private repository.
GITHUB_READ_TOKEN = env.str("GITHUB_READ_TOKEN", default="")
DOCS_BASE_URL = env.str(
    "DOCS_BASE_URL", default="https://github.com/nightscout/osaid-review/blob/main/docs/"
)

# Pull requests: how long each saved copy is trusted, in seconds
PULLS_FRESH_SECONDS = env.int(
    "PULLS_FRESH_SECONDS", default=180
)  # a repository's open pull requests
# The facts beside each row (CI checks, reviews, people, size) when the list itself has not
# changed. The list's ETag and updated_at do not move when a check run finishes, so this is the
# longest a list's CI or review cell can lag (plus up to PULLS_FRESH_SECONDS until the list is
# looked at again); a pull request that is new, updated or at another head commit gets fresh
# facts with the list. Ten minutes because: a build of these apps takes several minutes itself,
# so a finished run shows within about one more run's length; the pull request page reads its
# checks live; and a list watched all day then reads every repository's facts at most six times
# an hour, not twenty (GraphQL points are the budget the lists spend: GraphQL has no 304).
PULLS_FACTS_SECONDS = env.int("PULLS_FACTS_SECONDS", default=600)
# The lists' Refresh button reads a repository again, facts and all, at most this often, whoever
# presses it: a press within it reads nothing for that repository, and the page says when it was
# refreshed. Kept per repository in the database, so every worker and every person shares it.
PULLS_REFRESH_COOLDOWN_SECONDS = env.int("PULLS_REFRESH_COOLDOWN_SECONDS", default=60)
# A thread in each web worker syncs every project's pull requests this often, at start and after
# a sign-in (pulls.background); pages then read only the database. Off: pages read what is stale.
PULLS_BACKGROUND_SYNC = env.bool("PULLS_BACKGROUND_SYNC", default=True)
# A pull request's page is drawn from the reads saved in the database (pulls.prdata); those that
# are old are read again from GitHub after the page is sent, and the page shows what changed
# (pulls.pagerefresh). "background", or "inline": read them again while drawing the page.
PULLS_PAGE_REFRESH = env.str("PULLS_PAGE_REFRESH", default="background")
PULLS_SYNC_SECONDS = env.int("PULLS_SYNC_SECONDS", default=300)
# GitHub's webhook (pulls.webhook): the secret it signs with, which only the read App's settings
# and the deployment hold. Empty: no delivery is taken, and the sync above does it all.
GITHUB_WEBHOOK_SECRET = env.str("GITHUB_WEBHOOK_SECRET", default="")
# A repository its events name is read at most this often (pulls.events): checks come in bursts,
# and each read of the facts costs GraphQL points
PULLS_EVENT_SECONDS = env.int("PULLS_EVENT_SECONDS", default=20)
PULLS_KNOWN_REPO_SECONDS = env.int("PULLS_KNOWN_REPO_SECONDS", default=86400)  # fork resolution
PULLS_UNREADABLE_RECHECK_SECONDS = env.int("PULLS_UNREADABLE_RECHECK_SECONDS", default=60)
# Rows per page of a pull request list (`?page=`)
PULLS_PAGE_SIZE = env.int("PULLS_PAGE_SIZE", default=50)

# Starting runs. The stand-in driver of offline local mode moves a run on one step this often, and
# takes its step names (and each strategy's own) from this file.
FAKE_DRIVER_STEP_SECONDS = env.int("FAKE_DRIVER_STEP_SECONDS", default=5)
# A run still "starting" this long after it was asked for becomes "could not start"
RUN_START_TIMEOUT_SECONDS = env.int("RUN_START_TIMEOUT_SECONDS", default=600)
FAKE_RUNS_FILE = BASE_DIR / "fixtures" / "fake_runs.toml"
FAKE_ARTIFACTS_ROOT = BASE_DIR / "fixtures" / "artifacts"
# Runners whose tests run on this machine (drivers/local_process.py): off unless LOCAL_RUNS is set,
# here; settings_local turns them on unless LOCAL_RUNS=0. Each run's log, exit code and results go
# in a folder of its own under LOCAL_RUNS_DIR.
LOCAL_RUNS = env.bool("LOCAL_RUNS", default=False)
LOCAL_RUNS_DIR = Path(env.str("LOCAL_RUNS_DIR", default=str(DATA_DIR / "local-runs")))

# Following a run: how old a run's saved state may be before a page asks its driver again. A run
# page, its status.json, the API's /runs/<id>/ and the get_run tool use the first; a list of runs
# (the pages', the API's and list_runs') uses the second, and checks at most RUN_LIST_SYNC_MAX
# runs per request. An active run page asks every 5 seconds, so the first limit is a little under
# that: a check's answer is saved after the driver has replied, and at 5 every other ask would find
# it not yet old enough. A GitHub run being watched costs 2 API calls a check (1 while queued), at
# most about 1,800 an hour however many people watch it.
RUN_SYNC_SECONDS = env.int("RUN_SYNC_SECONDS", default=4)
RUN_LIST_SYNC_SECONDS = env.int("RUN_LIST_SYNC_SECONDS", default=60)
RUN_LIST_SYNC_MAX = env.int("RUN_LIST_SYNC_MAX", default=10)
# A thread in each web worker asks the drivers of the active runs this often (runs.background), so
# a run's saved state, which the API and the MCP tools read, is never much older than this. Off:
# only the pages, the API and the MCP tools ask, for the runs they show.
RUN_BACKGROUND_SYNC = env.bool("RUN_BACKGROUND_SYNC", default=True)
RUN_BACKGROUND_SYNC_SECONDS = env.int("RUN_BACKGROUND_SYNC_SECONDS", default=30)

# Autofill: an agent that reads a pull request and its code and fills in a strategy's form for the
# person to check (autofill/). AUTOFILL_BACKEND is auto, claude, fake or off. Auto: the stand-in
# (fake) in offline local mode; the claude command in live-read local mode when it is installed;
# elsewhere the claude command only when CLAUDE_CODE_OAUTH_TOKEN is set; else off, and no Autofill
# button is shown. The claude command signs in with CLAUDE_CODE_OAUTH_TOKEN when it is set, else
# with its own login on this computer. Everything else about it is a constant in autofill/.
AUTOFILL_BACKENDS = ("auto", "claude", "fake", "off")
AUTOFILL_BACKEND = env.str("AUTOFILL_BACKEND", default="auto").strip().lower()
if AUTOFILL_BACKEND not in AUTOFILL_BACKENDS:
    raise ImproperlyConfigured(f"AUTOFILL_BACKEND takes {', '.join(AUTOFILL_BACKENDS)}.")
AUTOFILL_MODEL = env.str("AUTOFILL_MODEL", default="claude-opus-5-5")
# Never written to a file or a log, and handed to the claude command alone
CLAUDE_CODE_OAUTH_TOKEN = env.str("CLAUDE_CODE_OAUTH_TOKEN", default="")

# Where asking for an autofill or an agentic review sends the message that starts a worker
# container for it (tasks/wake.py). Empty, as locally: it runs in a process of this server's own.
TASKS_WAKE_QUEUE_URL = env.str("TASKS_WAKE_QUEUE_URL", default="")
TASKS_WAKE_SQS_ENDPOINT_URL = env.str(
    "TASKS_WAKE_SQS_ENDPOINT_URL", default="https://sqs.mnq.fr-par.scaleway.com"
)
TASKS_WAKE_REGION = env.str("TASKS_WAKE_REGION", default="fr-par")
TASKS_WAKE_ACCESS_KEY_ID = env.str("TASKS_WAKE_ACCESS_KEY_ID", default="")
TASKS_WAKE_SECRET_ACCESS_KEY = env.str("TASKS_WAKE_SECRET_ACCESS_KEY", default="")
# The worker container (deploy/entrypoint.sh worker) answers the queue's trigger and nothing else
TASK_WORKER = env.bool("TASK_WORKER", default=False)
if TASK_WORKER:
    ROOT_URLCONF = "osaid_review.urls_worker"
    # The trigger calls the private container by its name inside the cluster, over plain HTTP and
    # signed in as nobody: the platform lets no one else reach it
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, ".svc.cluster.local"]
    SECURE_REDIRECT_EXEMPT = [*SECURE_REDIRECT_EXEMPT, r"^_worker/run$"]
    MIDDLEWARE = [m for m in MIDDLEWARE if not m.startswith("accounts.middleware.")]
# The worker container's request timeout. No session starts so late in a request that the timeout
# could cut it off
TASK_TIMEOUT_SECONDS = env.int("TASK_TIMEOUT_SECONDS", default=1800)

# Agentic review (reviews/, docs/agentic-review.md): an automated review of a pull request's head
# commit that follows the os-aid-review-kit copy in REVIEW_KIT_DIR (its tier presets, its static
# checks with its own rules, its review instructions and its record shape), with the same backend
# and model as Autofill. Its static tools (Semgrep, TruffleHog, Trivy) are in REVIEW_TOOLS_DIR,
# where deploy/tools/install.py puts them at pinned versions (/opt/review-tools in the image,
# .tools/ here locally), else on PATH; each runs for at most REVIEW_TOOL_SECONDS. Trivy reads the
# vulnerability database in REVIEW_TRIVY_CACHE_DIR (default: the tools folder's trivy-cache/), which
# install.py downloads once; a review never downloads it.
REVIEW_KIT_DIR = Path(env.str("REVIEW_KIT_DIR", default=str(REPO_DIR / "os-aid-review-kit")))
REVIEW_TOOLS_DIR = Path(env.str("REVIEW_TOOLS_DIR", default=str(REPO_DIR / ".tools")))
REVIEW_TOOL_SECONDS = env.int("REVIEW_TOOL_SECONDS", default=180)
REVIEW_TRIVY_CACHE_DIR = env.str(
    "REVIEW_TRIVY_CACHE_DIR", default=str(REVIEW_TOOLS_DIR / "trivy-cache")
)
