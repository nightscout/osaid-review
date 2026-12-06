import importlib
import sys
from pathlib import Path

import pytest
from django.test import Client
from django.urls import clear_url_caches

from github.fixtures import FixtureGateway, Identity
from osaid_review.localmode import OFFLINE, SQLITE_ENGINE

SHIPPED_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "github.toml"
SHIPPED_PULL_FIXTURES = SHIPPED_FIXTURES.with_name("github_pulls.toml")


def _reload_urls() -> None:
    clear_url_caches()
    for name in ("accounts.urls", "osaid_review.urls"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])


@pytest.fixture
def local_mode(settings, db, monkeypatch):
    """Local mode as settings_local sets it up, with the URLs routed to match.

    Returns a function that switches the mode, for tests that need more than one.
    """
    if settings.DATABASES["default"]["ENGINE"] != SQLITE_ENGINE:
        # The PostgreSQL run (TEST_DATABASE_URL): local mode refuses any database but SQLite,
        # rightly, and here the database is pytest's own throwaway one. The guard still checks
        # DEBUG and the hosts; test_localmode tests its database check.
        from accounts import local

        real_guard = local.assert_local_safe
        monkeypatch.setattr(
            local,
            "assert_local_safe",
            lambda debug, _databases, hosts, lan=frozenset(): real_guard(
                debug, {"default": {"ENGINE": SQLITE_ENGINE}}, hosts, lan
            ),
        )
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["localhost"]
    middleware = list(settings.MIDDLEWARE)
    middleware.insert(
        middleware.index("accounts.middleware.GateMiddleware"),
        "accounts.local.LocalAutoLoginMiddleware",
    )
    settings.MIDDLEWARE = middleware

    def set_mode(mode: str = OFFLINE) -> None:
        settings.LOCAL_MODE = mode
        _reload_urls()

    set_mode()
    # The local scripts run housekeeping (seed_demo) before serving, as a deployment does: the
    # projects' discovered repositories are saved before the first page.
    from pulls import discovery
    from registry import get_registry

    for project in get_registry().projects:
        discovery.refresh(project)
    yield set_mode
    settings.LOCAL_MODE = None
    _reload_urls()


@pytest.fixture
def local_client(local_mode) -> Client:
    """A browser talking to a local-mode server (a host the local-mode guard accepts)."""
    return Client(HTTP_HOST="localhost", enforce_csrf_checks=True)


def make_gateway(**identities: Identity) -> FixtureGateway:
    """The shipped invented GitHub data, with the given people (`name=Identity(...)`)."""
    return FixtureGateway.from_path(SHIPPED_FIXTURES, identities, pulls_path=SHIPPED_PULL_FIXTURES)


@pytest.fixture
def gateway(use_gateway) -> FixtureGateway:
    """A gateway in which the user "someone" is in the team the first project's rule names,
    so a test can sign in as "someone" with force_login."""
    return use_gateway(make_gateway(someone=Identity(teams={"nightscout/trio-codeowners"})))


@pytest.fixture
def clock(monkeypatch):
    """The clock the pull request caches go by, moved only when told: `clock.advance(seconds)`."""
    from datetime import timedelta

    from django.utils import timezone

    class Clock:
        current = timezone.now()

        def advance(self, seconds: float) -> None:
            self.current += timedelta(seconds=seconds)

    state = Clock()
    monkeypatch.setattr("pulls.clock.now", lambda: state.current)
    return state


@pytest.fixture(autouse=True)
def _clean_report_storage():
    """Stored reports are kept in memory for the whole process: none carries over to the next
    test (run ids start again from 1)."""
    from django.core.files.storage import default_storage

    yield
    if default_storage.exists("reports"):
        folders, _ = default_storage.listdir("reports")
        for folder in folders:
            _, files = default_storage.listdir(f"reports/{folder}")
            for name in files:
                default_storage.delete(f"reports/{folder}/{name}")
