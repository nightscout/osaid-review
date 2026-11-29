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
GITHUB_STARTUP_CHECKS = False  # tests set up the credentials they need
SESSION_TOKEN_KEY = Fernet.generate_key().decode()
SECURE_SSL_REDIRECT = False
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
# The default cache, in this process's memory, whatever CACHE_URL says (conftest clears it)
CACHES = caches_from_url("", key_prefix="osaid-review-tests")
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
