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
# in its query string (README, Not done yet), and the app logs nothing about requests itself
accesslog = None
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
