"""The background sync (pulls.background), the cap on GitHub requests in flight, and the database
pool's settings. Canned HTTP and the invented fixtures only."""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
import responses
from django.utils import timezone

from github import client as github_client
from github.client import GitHubClient
from housekeeping.models import Fact
from pulls import background
from pulls.models import Repository
from tests.pulls_helpers import Spy, discover, gateway_from, post, shipped_data

WEBAPP = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _not_woken():
    background._wake.clear()
    yield
    background._wake.clear()


@pytest.fixture
def spy(use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    spy.reset()
    return spy


# ---------------------------------------------------------------- one run


def test_a_run_syncs_every_projects_repositories_and_records_when(spy):
    assert background.run_once() == "synced"
    names = background.repos()
    assert spy.count("list_open_pulls") == len(names) > 20
    assert Repository.objects.filter(fetched_at__isnull=False).count() == len(names)
    done = Fact.objects.get(name=background.DONE)
    assert timezone.now() - done.checked_at < timedelta(seconds=5)
    running = Fact.objects.get(name=background.RUNNING)
    assert running.value == "" and running.checked_at < timezone.now()  # the lease is free


def test_a_scheduled_run_soon_after_another_is_skipped_but_a_forced_one_is_not(spy, clock):
    assert background.run_once() == "synced"
    spy.reset()
    assert background.run_once() == "fresh"
    assert spy.calls == []
    # at start and after a sign-in: whatever the last one's age (the lists, fresh, are not read)
    assert background.run_once(force=True) == "synced"


def test_a_run_while_another_holds_the_lease_is_skipped_even_forced(spy):
    Fact.objects.create(
        name=background.RUNNING,
        value="another-worker",
        checked_at=timezone.now() + timedelta(minutes=5),
    )
    assert background.run_once(force=True) == "busy"
    assert spy.calls == []
    # a lease its holder never gave back (the worker died) runs out
    Fact.objects.filter(name=background.RUNNING).update(
        checked_at=timezone.now() - timedelta(seconds=1)
    )
    assert background.run_once(force=True) == "synced"


def _done(by: str, seconds_ago: float) -> None:
    Fact.objects.update_or_create(
        name=background.DONE,
        defaults={"value": by, "checked_at": timezone.now() - timedelta(seconds=seconds_ago)},
    )


def test_the_scheduled_runs_stay_with_the_worker_that_synced_last(spy):
    """GitHub's "not modified" is per token and each worker has its own, so a list another
    worker read last would come back whole."""
    interval = 300  # PULLS_SYNC_SECONDS
    _done("another-worker", interval + 10)  # its next run is due, and it may be under way
    assert background.run_once() == "standby"
    assert spy.calls == []
    # this worker's own last sync, as old: its turn
    _done(background._holder(), interval + 10)
    assert background.run_once() == "synced"
    assert Fact.objects.get(name=background.DONE).value == background._holder()


def test_a_worker_takes_over_when_the_last_sync_is_a_minute_overdue(spy):
    _done("a-worker-that-is-gone", 300 + background.STANDBY_SECONDS + 1)
    assert background.run_once() == "synced"
    assert Fact.objects.get(name=background.DONE).value == background._holder()
    # and the other worker, were it still there, would now stand by


def test_a_forced_run_syncs_whoever_synced_last_and_has_the_runs_from_then_on(spy):
    _done("another-worker", 200)
    assert background.run_once() == "fresh"
    assert background.run_once(force=True) == "synced"
    assert Fact.objects.get(name=background.DONE).value == background._holder()


def test_a_standing_by_worker_sleeps_until_it_could_take_over(spy):
    assert background._next_wait(300) == 300  # nothing synced yet
    _done(background._holder(), 10)
    assert background._next_wait(300) == 300  # the runs are this worker's
    _done("another-worker", 200)  # takeover at 360 s old
    assert 160 <= background._next_wait(300) <= 162
    _done("another-worker", 10)
    assert background._next_wait(300) == 300  # never longer than an interval
    _done("another-worker", 359)
    assert background._next_wait(300) == background.SLACK_SECONDS  # nor a busy loop
    assert background._next_wait(0.05) == 0.05


def test_a_failed_run_gives_the_lease_back(spy, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("a bug")

    monkeypatch.setattr(background.sync, "refresh", broken)
    with pytest.raises(RuntimeError):
        background.run_once()
    assert Fact.objects.get(name=background.RUNNING).value == ""
    assert not Fact.objects.filter(name=background.DONE, value__gt="").exists()


# ---------------------------------------------------------------- pages


def test_where_the_thread_runs_a_page_only_reads_the_database(local_client, spy, monkeypatch):
    monkeypatch.setattr(background, "running", lambda: True)
    assert local_client.get("/").status_code == 200
    assert spy.count("list_open_pulls") == 0
    # Refresh still reads now
    post(local_client, "/")
    assert spy.count("list_open_pulls") > 0


def test_where_no_thread_runs_a_page_reads_what_is_stale(local_client, spy):
    assert background.running() is False
    local_client.get("/")
    assert spy.count("list_open_pulls") > 0


def test_waking_where_no_thread_runs_does_nothing():
    background.wake()
    assert background._wake.is_set() is False


def test_a_sign_in_wakes_the_thread(monkeypatch):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.signals import user_logged_in

    monkeypatch.setattr(background, "running", lambda: True)
    user = get_user_model().objects.create(username="someone")
    user_logged_in.send(sender=type(user), request=None, user=user)
    assert background._wake.is_set()


def test_switched_off_no_thread_starts(settings):
    settings.PULLS_BACKGROUND_SYNC = False
    assert background.start() is False
    assert background.running() is False


# ---------------------------------------------------------------- GitHub sees five at most


@responses.activate
def test_no_more_than_five_requests_are_in_flight_at_once():
    now = {"in_flight": 0, "most": 0}
    lock = threading.Lock()

    def slow(request):
        with lock:
            now["in_flight"] += 1
            now["most"] = max(now["most"], now["in_flight"])
        time.sleep(0.05)
        with lock:
            now["in_flight"] -= 1
        return 200, {}, "{}"

    responses.add_callback(responses.GET, "https://api.github.com/repos/o/r", callback=slow)
    gh = GitHubClient()
    threads = [
        threading.Thread(target=gh._send_once, args=("GET", "/repos/o/r", None)) for _ in range(12)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert github_client.MAX_IN_FLIGHT == 5
    assert now["most"] == 5


# ---------------------------------------------------------------- the database pool


def _databases(**env: str) -> dict:
    """DATABASES["default"] as settings.py makes it from this environment, in a fresh
    interpreter. Nothing connects."""
    environment = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "osaid_review.settings",
        "SECRET_KEY": "test-only-not-a-secret",
        **env,
    }
    script = (
        "import json; from django.conf import settings; "
        "print(json.dumps(settings.DATABASES['default'], default=str))"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=WEBAPP,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(done.stdout)


def test_postgres_gets_a_pool_of_connections_per_process():
    db = _databases(DATABASE_URL="postgres://u:p@db.invalid:5432/osaid")
    # 4 request threads, 5 pool threads, the pull request sync and the run sync
    assert db["OPTIONS"]["pool"]["max_size"] >= 12
    assert db["CONN_MAX_AGE"] == 0  # Django refuses a pool with persistent connections
    assert db["CONN_HEALTH_CHECKS"] is True


def test_without_the_pool_a_connection_is_kept_a_minute():
    db = _databases(DATABASE_URL="postgres://u:p@db.invalid:5432/osaid", DB_POOL="false")
    assert "pool" not in db.get("OPTIONS", {})
    assert db["CONN_MAX_AGE"] == 60
    sqlite = _databases(DATABASE_URL="sqlite:////tmp/x.sqlite3")
    assert "pool" not in sqlite.get("OPTIONS", {}) and sqlite["CONN_MAX_AGE"] == 60
