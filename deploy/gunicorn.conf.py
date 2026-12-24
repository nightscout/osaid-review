"""Gunicorn settings for Scaleway Serverless Containers; tune through the environment."""

import os

# The apps and settings are imported from webapp/ (manage.py does the same)
pythonpath = "webapp"


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


bind = f"0.0.0.0:{_int('PORT', 8080)}"
# Keep workers x threads in step with the container's concurrency threshold (infra/terraform)
workers = _int("WEB_CONCURRENCY", 2)
threads = _int("GUNICORN_THREADS", 4)
worker_class = "gthread"
# Not lower than the container's request timeout, so the platform cuts requests, not gunicorn
timeout = _int("GUNICORN_TIMEOUT", 60)
graceful_timeout = _int("GUNICORN_GRACEFUL_TIMEOUT", 20)
keepalive = _int("GUNICORN_KEEPALIVE", 5)
max_requests = _int("GUNICORN_MAX_REQUESTS", 1000)
max_requests_jitter = _int("GUNICORN_MAX_REQUESTS_JITTER", 100)
preload_app = True
# TLS terminates at Scaleway's proxy, which sets X-Forwarded-Proto
forwarded_allow_ips = "*"
# No access log: a /media/ address carries GitHub's short-lived signed URL of an image or video
# in its query string (README, Not done yet). The app logs a line per request itself, with the
# path but not the query (osaid_review.timing).
accesslog = None
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")


# Each worker has its own pool of database connections (osaid_review/settings.py): forget any
# pool the master made before the fork (it never opens one, but a pool's sockets must never be
# shared between processes).
def post_fork(server, worker):
    from django.db.backends.postgresql.base import DatabaseWrapper

    DatabaseWrapper._connection_pools.clear()


# Each worker starts its own threads (one started before the fork would not survive it): the push
# of its Prometheus metrics to Cockpit (osaid_review.metrics), with a last push as it exits, the
# background sync of the pull requests (pulls.background) and that of the active runs
# (runs.background).
def post_worker_init(worker):
    from django.conf import settings

    from osaid_review import metrics

    metrics.start_pushing(
        settings.COCKPIT_METRICS_PUSH_URL,
        settings.COCKPIT_METRICS_TOKEN,
        settings.METRICS_PUSH_SECONDS,
    )

    if settings.TASK_WORKER:
        return  # the web container has the syncs

    # The projects' pull requests, synced at once and every 5 minutes, so pages read only the
    # database (pulls.background). Workers and instances share the work through a lease.
    from pulls import background

    background.start()

    # The active test runs, asked about every 30 seconds, so the API and the MCP tools, which read
    # only the database, see a run end soon after it does (runs.background). One pass at a time.
    from runs import background as runs_background

    runs_background.start()

    # GitHub's events that a restart left unread (pulls.events)
    if settings.GITHUB_WEBHOOK_SECRET:
        from pulls import events

        events.wake()


def worker_exit(server, worker):
    from osaid_review import metrics

    metrics.flush()
