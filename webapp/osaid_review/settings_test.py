"""Test settings: dummy env, SQLite in memory, reports in memory."""

import os

_TEST_ENV = {
    "SECRET_KEY": "test-secret-key-not-for-production",
    "DATABASE_URL": "sqlite://:memory:",
    "ALLOWED_HOSTS": "testserver,localhost",
}
for _name, _value in _TEST_ENV.items():
    os.environ[_name] = _value

from cryptography.fernet import Fernet  # noqa: E402

from .cacheconfig import caches_from_url  # noqa: E402
from .settings import *  # noqa: E402

DEBUG = False
# No collected static files here: Django's own storage, and no whitenoise to look for them
MIDDLEWARE = [m for m in MIDDLEWARE if not m.startswith("whitenoise.")]
GITHUB_STARTUP_CHECKS = False  # tests set up the credentials they need
SESSION_TOKEN_KEY = Fernet.generate_key().decode()
SECURE_SSL_REDIRECT = False
# SQLite in memory, or the PostgreSQL server TEST_DATABASE_URL names (CI runs both; pytest-django
# makes and drops its own test database there)
DATABASES = {
    "default": (
        env.db_url("TEST_DATABASE_URL")
        if os.environ.get("TEST_DATABASE_URL")
        else {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    )
}
# The default cache, in this process's memory, whatever CACHE_URL says (conftest clears it)
CACHES = caches_from_url("", key_prefix="osaid-review-tests")
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
# A pull request's page reads an old saved read again while it is drawn, as the tests expect;
# the tests of the check after the page set "deferred" (pulls.pagerefresh)
PULLS_PAGE_REFRESH = "inline"
# The check of access after a sign-in runs only when a test asks (accounts.recheck.run_deferred)
SIGN_IN_RECHECK = "deferred"

# No administrator seeded by accounts/migrations/0002_initial_admin.py
INITIAL_ADMIN = False
