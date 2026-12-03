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


# Each worker pushes its own Prometheus metrics to Cockpit (osaid_review.metrics): a thread
# started in the worker (a thread started before the fork would not survive it), and a last
# push as it exits.
def post_worker_init(worker):
    from django.conf import settings

    from osaid_review import metrics

    metrics.start_pushing(
        settings.COCKPIT_METRICS_PUSH_URL,
        settings.COCKPIT_METRICS_TOKEN,
        settings.METRICS_PUSH_SECONDS,
    )


def worker_exit(server, worker):
    from osaid_review import metrics

    metrics.flush()
