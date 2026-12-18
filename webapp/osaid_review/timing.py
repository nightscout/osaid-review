"""Where a request's time goes: one log line per request, with its database queries, the new
database connections it opened and its calls to GitHub, counted and timed.

    request GET /pulls/example/ 200 in 21534 ms; db 312 queries 4012 ms, 8 new connections
    412 ms; github 121 calls 15230 ms

A view may add a label of its own at the end (`label`): /mcp says which method and tool, as in
"; mcp tools/call whoami", since its path is the same for every call. A label is made of names
the server knows, never of what the client sent.

The line carries the method, the path without its query string (a /media/ address carries
GitHub's signed URL there), the status and the numbers. Nothing from the request's headers,
cookies or body. /healthz and /static/ are not logged: they are the load balancer's and the
browser's, many times a minute.

With the database pool, a "new connection" is one taken from the pool (Django's
connection_created fires for each), and its time says whether it had to be opened.

The counters live in a context variable, so a thread the request hands work to (the pull
request lists' pool) adds to the request's own: it runs the work inside `attached(stats)`.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from django.db.backends.signals import connection_created
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse

from . import metrics

logger = logging.getLogger("osaid_review.timing")

UNLOGGED_PREFIXES = ("/healthz", "/static/")


@dataclass
class Stats:
    db_queries: int = 0
    db_seconds: float = 0.0
    db_connections: int = 0
    db_connect_seconds: float = 0.0
    github_calls: int = 0
    github_seconds: float = 0.0
    label: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, **amounts: float) -> None:
        with self._lock:
            for name, amount in amounts.items():
                setattr(self, name, getattr(self, name) + amount)


_current: ContextVar[Stats | None] = ContextVar("osaid_review_timing", default=None)


def current() -> Stats | None:
    """The counters of the request this thread is working for, if any."""
    return _current.get()


@contextmanager
def attached(stats: Stats | None) -> Iterator[None]:
    """Count what runs inside towards `stats` (a request's, taken with `current()` in the
    request's own thread). None counts nothing."""
    token = _current.set(stats)
    try:
        yield
    finally:
        _current.reset(token)


def label(text: str) -> None:
    """Name what this request did, at the end of its line (see the module's docstring)."""
    stats = _current.get()
    if stats is not None:
        stats.label = text


def record_github(method: str, path: str, status: int | None, seconds: float) -> None:
    """One call to GitHub, its media hosts or its download host. `path` is the API path, or
    "[download]" or "[media]"; `status` is None when there was no answer."""
    metrics.observe_github(method, path, status, seconds)
    stats = _current.get()
    if stats is not None:
        stats.add(github_calls=1, github_seconds=seconds)


def _db_timer(execute, sql, params, many, context):
    stats = _current.get()
    if stats is None:
        return execute(sql, params, many, context)
    started = time.perf_counter()
    try:
        return execute(sql, params, many, context)
    finally:
        stats.add(db_queries=1, db_seconds=time.perf_counter() - started)


@receiver(connection_created)
def _time_new_connection(sender, connection, **kwargs) -> None:
    """Every connection gets the query timer, once. Opening it is counted here, timed from
    the moment Django asked for it (`connect` sets that, see below)."""
    if _db_timer not in connection.execute_wrappers:
        connection.execute_wrappers.append(_db_timer)
    started = getattr(connection, "_osaid_connect_started", None)
    took = time.perf_counter() - started if started is not None else 0.0
    metrics.observe_db_connect(took)
    stats = _current.get()
    if stats is not None:
        stats.add(db_connections=1, db_connect_seconds=took)


def _patch_connect() -> None:
    """Note when a connection starts opening, so `_time_new_connection` can time it (Django
    sends connection_created only once it is open)."""
    from django.db.backends.base.base import BaseDatabaseWrapper

    if getattr(BaseDatabaseWrapper.connect, "_osaid_timed", False):
        return
    original = BaseDatabaseWrapper.connect

    def connect(self):
        self._osaid_connect_started = time.perf_counter()
        return original(self)

    connect._osaid_timed = True  # type: ignore[attr-defined]
    BaseDatabaseWrapper.connect = connect  # type: ignore[method-assign]


_patch_connect()


def counts(stats: Stats) -> str:
    """The database and GitHub part of a line: "db 3 queries 12 ms, 1 new connections 2 ms;
    github 4 calls 310 ms". Also for work done outside a request (pulls.pagerefresh)."""
    return (
        f"db {stats.db_queries} queries {stats.db_seconds * 1000:.0f} ms, "
        f"{stats.db_connections} new connections {stats.db_connect_seconds * 1000:.0f} ms; "
        f"github {stats.github_calls} calls {stats.github_seconds * 1000:.0f} ms"
    )


def line(method: str, path: str, status: int, seconds: float, stats: Stats) -> str:
    return f"request {method} {path} {status} in {seconds * 1000:.0f} ms; {counts(stats)}" + (
        f"; {stats.label}" if stats.label else ""
    )


class RequestTimingMiddleware:
    """Outermost, so the time includes every other middleware (the session, the gate)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path.startswith(UNLOGGED_PREFIXES):
            return self.get_response(request)
        stats = Stats()
        started = time.perf_counter()
        status = 500
        try:
            with attached(stats):
                response = self.get_response(request)
            status = response.status_code
            return response
        finally:
            seconds = time.perf_counter() - started
            logger.info(line(request.method or "-", request.path, status, seconds, stats))
            metrics.observe_request(
                request.method if request.method in METHODS else "other",
                route(request),
                status,
                seconds,
                db_queries=stats.db_queries,
                db_seconds=stats.db_seconds,
                github_calls=stats.github_calls,
                github_seconds=stats.github_seconds,
            )


METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


def route(request: HttpRequest) -> str:
    """The URL pattern the request matched, "unmatched" when none did: a label of few values,
    with no repository name or number in it."""
    match = getattr(request, "resolver_match", None)
    return (match.route or "unmatched") if match is not None else "unmatched"
