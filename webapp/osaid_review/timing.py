"""Where the time goes: one canonical log line per request, with everything needed to explain it.

    canonical-log-line work=request request_id=9f2c41d07a3be815 method=GET view=pull
    route=^pr/(?P<owner>[\\w.-]+)/(?P<repo>[\\w.-]+)/(?P<number>[0-9]+)/$ path=/pr/o/r/7/
    status=200 worker_active=2 worker_served=84 duration_ms=4210 cpu_ms=380 db_queries=41
    db_ms=310 db_connections=1 db_connect_ms=4 db_slowest_ms=95
    db_slowest="SELECT pulls_keptread" github_calls=3 github_ms=3105 github_wait_ms=620
    github_slowest_ms=2410 github_slowest="POST /graphql 200" step_pull_heading_ms=3300
    step_read_timeline_ms=2425 step_template_ms=290 worker=host-17

(on one line.) Work done outside a request writes the same line (`work`): the pull request sync,
a page's check of GitHub, the active run sync, a housekeeping step.

- `request_id` is made here, never taken from the client. Every other line logged while the
  request is worked on ends with the same `request_id=` (`WorkTag`), in pool threads too.
- `cpu_ms` is the request thread's own processor time: a slow request with little of it waited.
- `github_ms` adds up calls that ran side by side in pool threads, so it can exceed the
  request's own time. `github_wait_ms` is the time calls waited for their turn (github.client's
  MAX_IN_FLIGHT) before they were sent, and is not in `github_ms`.
- `step_<name>_ms` is the time in a function marked `@timed("<name>")`, slowest first, with
  `step_<name>_n` when it ran more than once. A step's time includes the steps, queries and calls
  inside it. Steps under a millisecond are left out.
- `worker_active` is how many requests the worker was answering when this one began (itself
  included), and `worker_served` how many it had begun: 1 is the first since it started.
- With the database pool, a "connection" is one taken from the pool (Django's connection_created
  fires for each), and its time says whether it had to be opened.

The line holds the path without its query string (a /media/ address carries GitHub's signed URL
there) and nothing from the request's headers, cookies or body; a query is named by its verb and
table, never its text. /healthz and /static/ are not logged: they are the load balancer's and the
browser's, many times a minute.

Two decorators do the timing, for the log and for Prometheus (metrics.py): `timed` for a step of
the app, and `github_call` for the functions that send a request to GitHub. The counters live in
a context variable, so a thread the request hands work to (the pull request lists' pool) adds to
the request's own: it runs the work inside `attached(stats)`.
"""

import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit

from django.db.backends.signals import connection_created
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse
from requests import RequestException, Response

from . import metrics

logger = logging.getLogger("osaid_review.timing")
github_logger = logging.getLogger("github.requests")

UNLOGGED_PREFIXES = ("/healthz", "/static/")

P = ParamSpec("P")
R = TypeVar("R")


# ---------------------------------------------------------------- key=value


_BARE = re.compile(r"[^\s\"=\x00-\x1f\x7f]+")


def _value(value: Any) -> str:
    """Quoted when it could be read as more than one value: a path is the client's to choose, and
    must not be able to forge a key or a line."""
    if isinstance(value, float):
        return f"{value:.0f}"
    text = str(value)
    return text if _BARE.fullmatch(text) else json.dumps(text)


def fields(pairs: dict[str, Any]) -> str:
    return " ".join(f"{key}={_value(value)}" for key, value in pairs.items())


# ---------------------------------------------------------------- the counters


@dataclass
class Stats:
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    level: int = logging.INFO  # of the canonical line
    db_queries: int = 0
    db_seconds: float = 0.0
    db_connections: int = 0
    db_connect_seconds: float = 0.0
    db_slowest: tuple[float, str] = (0.0, "")  # seconds, SQL
    github_calls: int = 0
    github_seconds: float = 0.0
    github_wait_seconds: float = 0.0
    github_slowest: tuple[float, str] = (0.0, "")  # seconds, "GET /path 200"
    steps: dict[str, tuple[int, float]] = field(default_factory=dict)  # name: times, seconds
    notes: dict[str, Any] = field(default_factory=dict)
    started: float = field(default_factory=time.perf_counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def seconds(self) -> float:
        """Since this work began."""
        return time.perf_counter() - self.started

    def note(self, **facts: Any) -> None:
        """Facts of this work's own for its line. Only what the server knows: never text the
        client sent, other than the path."""
        with self._lock:
            self.notes.update(facts)

    def add_query(self, seconds: float, sql: str) -> None:
        with self._lock:
            self.db_queries += 1
            self.db_seconds += seconds
            if seconds > self.db_slowest[0]:
                self.db_slowest = (seconds, sql)

    def add_connection(self, seconds: float) -> None:
        with self._lock:
            self.db_connections += 1
            self.db_connect_seconds += seconds

    def add_github(self, seconds: float, waited: float, what: str) -> None:
        with self._lock:
            self.github_calls += 1
            self.github_seconds += seconds
            self.github_wait_seconds += waited
            if seconds > self.github_slowest[0]:
                self.github_slowest = (seconds, what)

    def add_step(self, name: str, seconds: float) -> None:
        with self._lock:
            times, total = self.steps.get(name, (0, 0.0))
            self.steps[name] = (times + 1, total + seconds)


_current: ContextVar[Stats | None] = ContextVar("osaid_review_timing", default=None)
_steps: ContextVar[tuple[str, ...]] = ContextVar("osaid_review_steps", default=())  # innermost last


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


def note(**facts: Any) -> None:
    """Add facts to the line of the request being answered, if any (see Stats.note)."""
    stats = _current.get()
    if stats is not None:
        stats.note(**facts)


class WorkTag(logging.Filter):
    """Gives every record `work_tag`: " request_id=<id>" while a request (or other `work`) is
    being done in this thread, else nothing. The console's format ends with it (settings)."""

    def filter(self, record: logging.LogRecord) -> bool:
        stats = _current.get()
        record.work_tag = f" request_id={stats.request_id}" if stats is not None else ""
        return True


# ---------------------------------------------------------------- the decorators


def timed(step: str | Callable[..., str]) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Time every call of a function as a step: on the request's line and in the
    osaid_step_duration_seconds histogram. `step` is its name, or works one out from the call's
    arguments; the name is a metric label, so it must be one of a few fixed words, never a
    repository, a number or a person. Mark a function that does the work, not one that mostly
    answers from what the request already holds. A step inside itself is counted once."""

    def decorate(work: Callable[P, R]) -> Callable[P, R]:
        @wraps(work)
        def timed_work(*args: P.args, **kwargs: P.kwargs) -> R:
            name = step if isinstance(step, str) else step(*args, **kwargs)
            around = _steps.get()
            if name in around:
                return work(*args, **kwargs)
            token = _steps.set((*around, name))
            started = time.perf_counter()
            try:
                return work(*args, **kwargs)
            finally:
                took = time.perf_counter() - started
                _steps.reset(token)
                metrics.observe_step(name, took)
                stats = _current.get()
                if stats is not None:
                    stats.add_step(name, took)

        return timed_work

    return decorate


API_HOST = "api.github.com"
# The segment after one of these in an API path is a person's login
_BEFORE_LOGIN = re.compile(r"/(collaborators|memberships|users)/[^/]+")


def github_call(
    *,
    slots: threading.Semaphore | None = None,
    hosts: tuple[str, ...] = (API_HOST,),
    elsewhere: str = "[download]",
) -> Callable[[Callable[..., Response]], Callable[..., Response]]:
    """Time and log every request a function sends to GitHub: `send(method, url, **kwargs)`,
    which returns the response or raises requests' own exception. Everything that asks GitHub for
    something goes through a function marked with it.

    `slots` is a limit to wait for before sending; the wait is timed apart from the call. The path
    is logged for `hosts` only, without its query and with logins left out. Any other host (where
    GitHub sends downloads and images from) is logged by its name alone, since the path and query
    there are a pre-signed credential, and counted as `elsewhere`."""

    def decorate(send: Callable[..., Response]) -> Callable[..., Response]:
        @wraps(send)
        def timed_send(method: str, url: str, **kwargs: Any) -> Response:
            parts = urlsplit(url)
            known = parts.hostname in hosts
            path = parts.path if known else elsewhere
            shown = _BEFORE_LOGIN.sub(r"/\1/:login", path) if known else f"[{parts.hostname}]"
            asked = time.perf_counter()
            if slots is not None:
                slots.acquire()
            started = time.perf_counter()
            status, error = None, ""
            try:
                response = send(method, url, **kwargs)
                status = response.status_code
                return response
            except RequestException as exc:
                error = type(exc).__name__
                raise
            finally:
                took = time.perf_counter() - started
                if slots is not None:
                    slots.release()
                record_github(method, path, status, took, started - asked, shown)
                line = {
                    "method": method,
                    "path": shown,
                    "status": "none" if status is None else status,
                    "duration_ms": took * 1000,
                    "wait_ms": (started - asked) * 1000,
                }
                if error:
                    line["error"] = error
                if step := _steps.get():
                    line["step"] = step[-1]
                github_logger.log(
                    logging.WARNING if status is None else logging.INFO,
                    "github-request %s",
                    fields(line),
                )

        return timed_send

    return decorate


def record_github(
    method: str,
    path: str,
    status: int | None,
    seconds: float,
    waited: float = 0.0,
    shown: str = "",
) -> None:
    """One call to GitHub, its media hosts or its download host. `path` is the API path, or
    "[download]" or "[media]"; `status` is None when there was no answer; `shown` is what the line
    calls it, when that is not `path`."""
    metrics.observe_github(method, path, status, seconds, waited)
    stats = _current.get()
    if stats is not None:
        what = f"{method} {shown or path} {'none' if status is None else status}"
        stats.add_github(seconds, waited, what)


# ---------------------------------------------------------------- the database


def _db_timer(execute, sql, params, many, context):
    stats = _current.get()
    if stats is None:
        return execute(sql, params, many, context)
    started = time.perf_counter()
    try:
        return execute(sql, params, many, context)
    finally:
        stats.add_query(time.perf_counter() - started, sql)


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
        stats.add_connection(took)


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

_VERB = re.compile(r"\s*([A-Za-z]+)")
_TABLE = re.compile(r'\b(?:FROM|INTO|UPDATE)\s+"(\w+)"')


def _statement(sql: Any) -> str:
    """ "SELECT pulls_keptread": enough to find the query, and none of its text."""
    verb, table = _VERB.match(str(sql)), _TABLE.search(str(sql))
    return " ".join([verb[1].upper() if verb else "-", *([table[1]] if table else [])])


# ---------------------------------------------------------------- the canonical line


def line(work_name: str, seconds: float, cpu_seconds: float, stats: Stats) -> str:
    pairs: dict[str, Any] = {
        "work": work_name,
        "request_id": stats.request_id,
        **stats.notes,
        "duration_ms": seconds * 1000,
        "cpu_ms": cpu_seconds * 1000,
        "db_queries": stats.db_queries,
        "db_ms": stats.db_seconds * 1000,
        "db_connections": stats.db_connections,
        "db_connect_ms": stats.db_connect_seconds * 1000,
    }
    if stats.db_queries:
        pairs["db_slowest_ms"] = stats.db_slowest[0] * 1000
        pairs["db_slowest"] = _statement(stats.db_slowest[1])
    pairs["github_calls"] = stats.github_calls
    pairs["github_ms"] = stats.github_seconds * 1000
    pairs["github_wait_ms"] = stats.github_wait_seconds * 1000
    if stats.github_calls:
        pairs["github_slowest_ms"] = stats.github_slowest[0] * 1000
        pairs["github_slowest"] = stats.github_slowest[1]
    for name, (times, total) in sorted(stats.steps.items(), key=lambda s: -s[1][1]):
        if total < 0.001:
            continue
        pairs[f"step_{name}_ms"] = total * 1000
        if times > 1:
            pairs[f"step_{name}_n"] = times
    pairs["worker"] = metrics.instance()
    return f"canonical-log-line {fields(pairs)}"


@contextmanager
def work(name: str) -> Iterator[Stats]:
    """Count what runs inside, and log its canonical line however it ends."""
    stats = Stats()
    cpu = time.thread_time()
    try:
        with attached(stats):
            yield stats
    finally:
        text = line(name, stats.seconds, time.thread_time() - cpu, stats)
        logger.log(stats.level, "%s", text)


class RequestTimingMiddleware:
    """Outermost, so the time includes every other middleware (the session, the gate)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self._lock = threading.Lock()
        self._active = self._served = 0

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path.startswith(UNLOGGED_PREFIXES):
            return self.get_response(request)
        with self._lock:
            self._active += 1
            self._served += 1
            worker = {"worker_active": self._active, "worker_served": self._served}
        method = request.method if request.method in METHODS else "other"
        status = 500
        with work("request") as stats:
            try:
                response = self.get_response(request)
                status = response.status_code
                return response
            finally:
                with self._lock:
                    self._active -= 1
                stats.note(
                    method=method,
                    view=view_name(request),
                    route=route(request),
                    path=request.path,
                    status=status,
                    **worker,
                )
                metrics.observe_request(
                    method,
                    route(request),
                    status,
                    stats.seconds,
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


def view_name(request: HttpRequest) -> str:
    """The matched pattern's name (`pull_files`), "-" for none."""
    match = getattr(request, "resolver_match", None)
    return (match.view_name or "-") if match is not None else "-"
