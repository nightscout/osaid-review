"""CACHES, read from CACHE_URL (see settings.py and the README's "Cache" section).

Unset, the cache is Django's LocMemCache: in each process's memory, lost on restart, and big
enough (LOCMEM_MAX_ENTRIES) for a few hundred pull requests' worth of reads. A deployment points
CACHE_URL at a shared cache instead, and every process then shares one cache that outlives a
restart: a Redis server, or a table in the app's own database (dbcache://<table>, made by
`manage.py createcachetable`; the deployment in infra/ uses this). Nothing else changes: the code
only ever talks to Django's cache (osaid_review.caching).

The URL takes django-environ's forms. redis://, rediss:// and rediscache:// always mean Django's
built-in RedisCache, which needs the `redis` package (django-environ would otherwise choose
django-redis whenever that happens to be installed). The URL's query string carries the backend's
options; for Redis, connect and read timeouts default to REDIS_TIMEOUT_SECONDS, so a cache server
that does not answer costs a second (and then a pause: osaid_review.caching) rather than a hung
page. Keys are prefixed with CACHE_KEY_PREFIX and VERSION below, whatever the URL says.

This module imports nothing from Django's cache: settings.py imports it.
"""

import re

import environ
from django.core.exceptions import ImproperlyConfigured

LOCMEM = "django.core.cache.backends.locmem.LocMemCache"
DATABASE = "django.core.cache.backends.db.DatabaseCache"
REDIS = "django.core.cache.backends.redis.RedisCache"
REDIS_SCHEMES = ("redis", "rediss", "rediscache")

LOCMEM_MAX_ENTRIES = 5000  # Django's default of 300 holds about nine fully browsed pull requests
# A table holds what every process reads, so more: still a small table (each row a pickled reply)
DATABASE_MAX_ENTRIES = 20000
REDIS_TIMEOUT_SECONDS = 1
DEFAULT_KEY_PREFIX = "osaid-review"
# Bump when the shape of anything cached changes (the dataclasses in github/gateway.py, the tuples
# osaid_review.caching's callers store), so that a shared cache that outlives a deploy is not read
# by code expecting another shape. A value that no longer unpickles is a miss anyway.
VERSION = 1

_KEY_PREFIX = re.compile(r"[A-Za-z0-9._-]{0,64}")


def caches_from_url(url: str, key_prefix: str = DEFAULT_KEY_PREFIX) -> dict:
    """The CACHES setting for CACHE_URL `url` ("" for the default) and CACHE_KEY_PREFIX."""
    if not _KEY_PREFIX.fullmatch(key_prefix or ""):
        raise ImproperlyConfigured(
            "CACHE_KEY_PREFIX takes up to 64 letters, digits, '.', '_' and '-'."
        )
    url = (url or "").strip()
    if not url:
        config: dict = {"BACKEND": LOCMEM, "LOCATION": "osaid-review"}
    else:
        scheme = url.split(":", 1)[0].lower()
        backend = REDIS if scheme in REDIS_SCHEMES else None
        config = environ.Env.cache_url_config(url, backend=backend)  # ImproperlyConfigured if bad
    options = config.setdefault("OPTIONS", {})
    if config["BACKEND"] == LOCMEM:
        options.setdefault("MAX_ENTRIES", LOCMEM_MAX_ENTRIES)
    elif config["BACKEND"] == DATABASE:
        options.setdefault("MAX_ENTRIES", DATABASE_MAX_ENTRIES)
    elif config["BACKEND"] == REDIS:
        options.setdefault("socket_connect_timeout", REDIS_TIMEOUT_SECONDS)
        options.setdefault("socket_timeout", REDIS_TIMEOUT_SECONDS)
    config["KEY_PREFIX"] = key_prefix
    config["VERSION"] = VERSION
    return {"default": config}
