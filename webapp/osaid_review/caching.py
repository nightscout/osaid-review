"""Django's cache, used so that a cache that is down or misbehaving never breaks a page.

Everything the app keeps in a cache goes through here, into Django's default cache. Settings
choose it from CACHE_URL (osaid_review/cacheconfig.py): each process's own memory by default, or a
shared Redis server in a deployment, where every process reads what another one stored.

What may be stored, and how:

- Facts read from GitHub that are the same for everyone allowed to read them (replies with their
  ETags, a pull request's parsed reads, which installation covers a repository), and small flags.
  Never a token, a private key, a JWT or anything else secret: a cache server is usually reachable
  without authentication or encryption by anything on its network. Tokens are kept in each
  process's memory only (github/apps.py, github/personal.py, github/live.py).
- Keys from `key`: a short fixed prefix and a SHA-256 of the parts, so a key built from a URL, a
  repository name or anything else a person typed is bounded and holds only safe characters.
- Values that pickle: plain data and frozen dataclasses, never a socket, lock, session or file.
- Any error from the cache (the server down or slow, a value that will not unpickle after a
  deploy) is a miss on reading and nothing on writing, and is logged by its type only, at most
  once a minute. When the server itself fails (a connection error or a timeout), this process
  leaves the cache alone for PAUSE_SECONDS, so a server that does not answer costs one timeout
  rather than one per read.
"""

import hashlib
import logging
import re
import time
from typing import Any

from django.core.cache import cache

logger = logging.getLogger(__name__)

LOG_EVERY = 60.0  # seconds between two warnings about the cache failing
PAUSE_SECONDS = 30.0  # how long the cache is not used after its server failed
SERVER_LIBRARIES = ("redis", "pymemcache")  # whose exceptions mean the server is in trouble
_PREFIX = re.compile(r"[a-z][a-z0-9-]{0,39}")
_last_warning = float("-inf")
_paused_until = float("-inf")


def key(prefix: str, *parts: Any) -> str:
    """A cache key: `prefix` (a fixed, lower-case word of the caller's) and a hash of `parts`,
    which may be anything with a stable repr: names, numbers, paths, tuples of them."""
    if not _PREFIX.fullmatch(prefix):
        raise ValueError("a cache key prefix is a short lower-case word")
    return f"{prefix}:{hashlib.sha256(repr(parts).encode()).hexdigest()}"


def get(name: str, default: Any = None) -> Any:
    """What is kept under `name`, or `default` when nothing is or the cache fails."""
    if _paused():
        return default
    try:
        return cache.get(name, default)
    except Exception as exc:
        _failed("read", exc)
        return default


def set(name: str, value: Any, timeout: float | None) -> None:  # named as Django's is
    """Keep `value` for `timeout` seconds (None: until evicted). Does nothing if the cache fails,
    or if the value will not pickle."""
    if _paused():
        return
    try:
        cache.set(name, value, timeout)
    except Exception as exc:
        _failed("write", exc)


def delete(name: str) -> None:
    if _paused():
        return
    try:
        cache.delete(name)
    except Exception as exc:
        _failed("delete", exc)


def _paused() -> bool:
    return time.monotonic() < _paused_until


def _failed(what: str, exc: Exception) -> None:
    """Log the failure (its type only, never a key or a value) and, if the server failed rather
    than the value, pause. Socket errors are OSError; the clients raise their own."""
    global _last_warning, _paused_until
    moment = time.monotonic()
    server = isinstance(exc, OSError) or type(exc).__module__.split(".")[0] in SERVER_LIBRARIES
    if server:
        _paused_until = moment + PAUSE_SECONDS
    if moment - _last_warning >= LOG_EVERY:
        _last_warning = moment
        logger.warning(
            "cache %s failed (%s): treated as a miss%s",
            what,
            type(exc).__name__,
            f", and not used for {PAUSE_SECONDS:.0f} s" if server else "",
        )
