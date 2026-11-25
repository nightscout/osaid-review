"""Test settings: dummy env, SQLite in memory, reports in memory."""

import os

_TEST_ENV = {
    "SECRET_KEY": "test-secret-key-not-for-production",
    "DATABASE_URL": "sqlite://:memory:",
    "ALLOWED_HOSTS": "testserver,localhost",
}
for _name, _value in _TEST_ENV.items():
    os.environ[_name] = _value

from .settings import *  # noqa: E402

DEBUG = False
SECURE_SSL_REDIRECT = False
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
