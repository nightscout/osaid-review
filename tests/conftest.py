import importlib
import sys

import pytest
from django.test import Client
from django.urls import clear_url_caches

from osaid_review.localmode import OFFLINE


def _reload_urls() -> None:
    clear_url_caches()
    for name in ("accounts.urls", "osaid_review.urls"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])


@pytest.fixture
def local_mode(settings, db):
    """Local mode as settings_local sets it up, with the URLs routed to match.

    Returns a function that switches the mode, for tests that need more than one.
    """
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["localhost"]
    settings.MIDDLEWARE = [
        "accounts.local.LocalAutoLoginMiddleware"
        if m == "accounts.middleware.GateMiddleware"
        else m
        for m in settings.MIDDLEWARE
    ]

    def set_mode(mode: str = OFFLINE) -> None:
        settings.LOCAL_MODE = mode
        _reload_urls()

    set_mode()
    yield set_mode
    settings.LOCAL_MODE = None
    _reload_urls()


@pytest.fixture
def local_client(local_mode) -> Client:
    """A browser talking to a local-mode server (a host the local-mode guard accepts)."""
    return Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
