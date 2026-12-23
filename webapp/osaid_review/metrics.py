"""Prometheus metrics, pushed to Scaleway Cockpit.

Cockpit does not scrape: each gunicorn worker pushes its own registry there every
METRICS_PUSH_SECONDS with Prometheus remote-write, from a daemon thread that gunicorn's
post_worker_init hook starts (deploy/gunicorn.conf.py), and once more when the worker exits.
Every series carries `job="osaid-review"` and `instance="<host>-<pid>"`, so workers and container
instances never overwrite each other: sum over `instance` to see the whole app. Nothing is
pushed unless COCKPIT_METRICS_PUSH_URL and COCKPIT_METRICS_TOKEN are set (Terraform sets them in
prod), so local runs, tests and management commands push nothing.

The series (docs/deployment.md, "Metrics"):

    osaid_http_requests_total{method,route,status}             counter
    osaid_http_request_duration_seconds{method,route}          histogram
    osaid_http_request_db_queries_total{route}                 counter
    osaid_http_request_db_seconds_total{route}                 counter
    osaid_http_request_github_calls_total{route}               counter
    osaid_http_request_github_seconds_total{route}             counter
    osaid_db_connections_opened_total                          counter
    osaid_db_connect_seconds                                   histogram
    osaid_github_requests_total{method,endpoint,status}        counter
    osaid_github_request_duration_seconds{method,endpoint}     histogram
    osaid_github_wait_seconds                                  histogram
    osaid_step_duration_seconds{step}                          histogram
    osaid_background_sync_seconds{outcome}                     histogram
    process_*, python_*                                        prometheus_client's own

`route` is Django's URL pattern (`pr/<str:owner>/<str:repo>/<int:number>/`), "unmatched" when
none matched: never a path, so no repository name or number becomes a label. `endpoint` is a
GitHub API path with every name and number replaced (`/repos/:owner/:repo/installation`);
"[download]" and "[media]" stand for the hosts GitHub sends downloads and images from. `step` is a
name given in the code (osaid_review.timing.timed).

The push is remote-write 1.0: a snappy-compressed protobuf WriteRequest, encoded here (it is
four small messages) rather than by a dependency. The token goes in the X-Token header and is
never logged.
"""

import logging
import math
import os
import socket
import struct
import threading
import time

import cramjam
import prometheus_client
import requests
from prometheus_client import REGISTRY, Counter, Histogram

logger = logging.getLogger(__name__)

# The *_created series double what is pushed and say nothing a counter's reset does not
prometheus_client.disable_created_metrics()

JOB = "osaid-review"
PUSH_TIMEOUT = 10  # seconds

HTTP_REQUESTS = Counter(
    "osaid_http_requests_total",
    "Requests answered, by method, URL pattern and status.",
    ["method", "route", "status"],
)
HTTP_SECONDS = Histogram(
    "osaid_http_request_duration_seconds",
    "Time to answer a request, middleware included.",
    ["method", "route"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60),
)
HTTP_DB_QUERIES = Counter(
    "osaid_http_request_db_queries_total",
    "Database queries made for requests, by URL pattern.",
    ["route"],
)
HTTP_DB_SECONDS = Counter(
    "osaid_http_request_db_seconds_total",
    "Time in database queries for requests, by URL pattern.",
    ["route"],
)
HTTP_GITHUB_CALLS = Counter(
    "osaid_http_request_github_calls_total",
    "Calls to GitHub made for requests, by URL pattern.",
    ["route"],
)
HTTP_GITHUB_SECONDS = Counter(
    "osaid_http_request_github_seconds_total",
    "Time in calls to GitHub for requests, by URL pattern (pool threads add up: it can exceed "
    "the request's own time).",
    ["route"],
)
DB_CONNECTIONS = Counter(
    "osaid_db_connections_opened_total",
    "Database connections opened.",
)
DB_CONNECT_SECONDS = Histogram(
    "osaid_db_connect_seconds",
    "Time to open a database connection.",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
GITHUB_REQUESTS = Counter(
    "osaid_github_requests_total",
    'Calls to GitHub, by method, endpoint and status ("none" when there was no answer).',
    ["method", "endpoint", "status"],
)
GITHUB_SECONDS = Histogram(
    "osaid_github_request_duration_seconds",
    "Time of one call to GitHub.",
    ["method", "endpoint"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15),
)
GITHUB_WAIT_SECONDS = Histogram(
    "osaid_github_wait_seconds",
    "Time a call to GitHub waited for its turn (github.client.MAX_IN_FLIGHT) before it was sent.",
    buckets=(0.01, 0.1, 0.5, 1, 2.5, 10),
)
# Few buckets: every step is a series for each, and Cockpit bills by the sample
STEP_SECONDS = Histogram(
    "osaid_step_duration_seconds",
    "Time of one step of the app (osaid_review.timing.timed), the steps inside it included.",
    ["step"],
    buckets=(0.1, 0.5, 1, 2.5, 10),
)

BACKGROUND_SYNCS = Histogram(
    "osaid_background_sync_seconds",
    "Time of one background sync of the projects' pull requests (pulls.background), by outcome.",
    ["outcome"],
    buckets=(1, 2.5, 5, 10, 20, 40, 60, 120, 300),
)


# ---------------------------------------------------------------- recording


def observe_request(
    method: str,
    route: str,
    status: int,
    seconds: float,
    *,
    db_queries: int,
    db_seconds: float,
    github_calls: int,
    github_seconds: float,
) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_SECONDS.labels(method, route).observe(seconds)
    if db_queries:
        HTTP_DB_QUERIES.labels(route).inc(db_queries)
        HTTP_DB_SECONDS.labels(route).inc(db_seconds)
    if github_calls:
        HTTP_GITHUB_CALLS.labels(route).inc(github_calls)
        HTTP_GITHUB_SECONDS.labels(route).inc(github_seconds)


def observe_background_sync(outcome: str, seconds: float) -> None:
    BACKGROUND_SYNCS.labels(outcome).observe(seconds)


def observe_db_connect(seconds: float) -> None:
    DB_CONNECTIONS.inc()
    DB_CONNECT_SECONDS.observe(seconds)


def observe_step(step: str, seconds: float) -> None:
    STEP_SECONDS.labels(step).observe(seconds)


def observe_github(
    method: str, path: str, status: int | None, seconds: float, waited: float = 0.0
) -> None:
    where = endpoint(path)
    GITHUB_REQUESTS.labels(method, where, str(status) if status is not None else "none").inc()
    GITHUB_SECONDS.labels(method, where).observe(seconds)
    GITHUB_WAIT_SECONDS.observe(waited)


# The words of GitHub's API paths that this app calls; any other segment is a name or a number
_WORDS = frozenset(
    {
        "repos",
        "repositories",
        "orgs",
        "users",
        "user",
        "app",
        "installation",
        "installations",
        "access_tokens",
        "pulls",
        "commits",
        "files",
        "compare",
        "tarball",
        "zipball",
        "actions",
        "jobs",
        "logs",
        "runs",
        "artifacts",
        "zip",
        "cancel",
        "workflows",
        "dispatches",
        "check-runs",
        "annotations",
        "status",
        "statuses",
        "collaborators",
        "permission",
        "teams",
        "memberships",
        "issues",
        "graphql",
        # Sign-in's, on github.com (accounts.adapter)
        "login",
        "oauth",
        "access_token",
    }
)


def endpoint(path: str) -> str:
    """The API path with its names and numbers replaced, for a label of few values:
    /repos/a/b/pulls/7/files -> /repos/:owner/:repo/pulls/:x/files. A file's path in
    /contents/ is dropped whole."""
    if path.startswith("["):
        return path
    segments = [s for s in path.split("/") if s]
    out: list[str] = []
    i = 0
    if segments[:1] == ["repos"] and len(segments) >= 3:
        out, i = ["repos", ":owner", ":repo"], 3
    for segment in segments[i:]:
        if out and out[-1] == "contents":
            out.append(":path")
            break
        out.append(segment if segment in _WORDS or segment == "contents" else ":x")
    return "/" + "/".join(out)


# ---------------------------------------------------------------- remote-write


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field(number: int, payload: bytes) -> bytes:
    """A length-delimited protobuf field."""
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def encode(series: list[tuple[list[tuple[str, str]], float]], timestamp_ms: int) -> bytes:
    """A remote-write WriteRequest (prometheus/prompb), uncompressed:

        WriteRequest { repeated TimeSeries timeseries = 1; }
        TimeSeries   { repeated Label labels = 1; repeated Sample samples = 2; }
        Label        { string name = 1; string value = 2; }
        Sample       { double value = 1; int64 timestamp = 2; }

    Each series' labels are sorted by name, as the protocol requires. Sample.value is a
    fixed64 (wire type 1), Sample.timestamp a varint (wire type 0)."""
    out = bytearray()
    for labels, value in series:
        body = bytearray()
        for name, label_value in sorted(labels):
            body += _field(1, _field(1, name.encode()) + _field(2, label_value.encode()))
        sample = (
            _varint(1 << 3 | 1)
            + struct.pack("<d", value)
            + _varint(2 << 3 | 0)
            + _varint(timestamp_ms)
        )
        body += _field(2, sample)
        out += _field(1, bytes(body))
    return bytes(out)


def instance() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def collect() -> list[tuple[list[tuple[str, str]], float]]:
    """Every sample of the registry, with the job and this process's instance."""
    base = [("job", JOB), ("instance", instance())]
    series = []
    for family in REGISTRY.collect():
        for sample in family.samples:
            if isinstance(sample.value, float) and math.isnan(sample.value):
                continue
            labels = [("__name__", sample.name), *base, *sample.labels.items()]
            series.append((labels, float(sample.value)))
    return series


class Pusher:
    def __init__(self, url: str, token: str, interval: float) -> None:
        self.url = url
        self.token = token
        self.interval = interval
        self.session = requests.Session()
        self.stop = threading.Event()
        self.lock = threading.Lock()  # one push at a time: the thread's and the exit's

    def push(self) -> bool:
        body = cramjam.snappy.compress_raw(encode(collect(), int(time.time() * 1000)))
        with self.lock:
            try:
                response = self.session.post(
                    self.url,
                    data=bytes(body),
                    headers={
                        "Content-Type": "application/x-protobuf",
                        "Content-Encoding": "snappy",
                        "X-Prometheus-Remote-Write-Version": "0.1.0",
                        "User-Agent": "osaid-review",
                        "X-Token": self.token,
                    },
                    timeout=PUSH_TIMEOUT,
                )
            except requests.RequestException as error:
                logger.warning("metrics push failed: %s", type(error).__name__)
                return False
        if response.status_code >= 300:
            logger.warning("metrics push answered %s", response.status_code)
            return False
        return True

    def run(self) -> None:
        # At once, so a counter's zero is there before it climbs
        while True:
            try:
                self.push()
            except Exception:  # never let a metric take the worker down
                logger.exception("metrics push crashed")
            if self.stop.wait(self.interval):
                return


_pusher: Pusher | None = None
_pusher_pid: int | None = None
_pusher_lock = threading.Lock()


def start_pushing(url: str, token: str, interval: float) -> bool:
    """Start this process's push thread (once per process). False when not configured."""
    global _pusher, _pusher_pid
    if not url or not token:
        return False
    with _pusher_lock:
        if _pusher is not None and _pusher_pid == os.getpid():
            return False
        _pusher = Pusher(url, token, interval)
        _pusher_pid = os.getpid()
        threading.Thread(target=_pusher.run, name="metrics-push", daemon=True).start()
    logger.info("metrics push every %.0f s as instance %s", interval, instance())
    return True


def flush() -> None:
    """One last push, when the worker exits, so its final counts are not lost."""
    pusher = _pusher if _pusher_pid == os.getpid() else None
    if pusher is not None:
        pusher.stop.set()
        pusher.push()
