"""The queue autofills and agentic reviews wait in (tasks.runner), the message that wakes the worker
container (tasks.wake), and the worker itself (tasks.worker). No session's process and no message is
real: each is recorded."""

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import close_old_connections, connection, connections
from django.test import Client
from django.utils import timezone

from autofill import backends as model_backends
from autofill import runner as autofills
from autofill.models import Autofill
from reviews import comment
from reviews import runner as reviews
from reviews.models import AgenticReview
from runs import background
from tasks import runner as tasks
from tasks import wake, worker
from tasks.runner import FAILED, QUEUED, RUNNING, SUCCEEDED
from tests.autofill_helpers import FakeClaude, make_autofill
from tests.pulls_helpers import hand_gateway
from tests.test_reviews import make_review

pytestmark = pytest.mark.django_db

QUEUE = "https://sqs.example.test/a-queue"
ELSEWHERE = "another-computer"


@pytest.fixture(autouse=True)
def _quick(settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path / "data"
    settings.TASKS_AT_ONCE = 2
    monkeypatch.setattr(model_backends, "_pause", lambda seconds: None)
    monkeypatch.setattr("reviews.prompt.StandIn.step_seconds", 0)


@pytest.fixture
def started(monkeypatch):
    """The processes that would have run: what each was to run, as `manage.py` is told it."""
    made: list[list[str]] = []

    class Process:
        pid = os.getpid()  # one that is alive

        def __init__(self, args, **kwargs):
            made.append(args[2:])

    monkeypatch.setattr(tasks.subprocess, "Popen", Process)
    return made


@pytest.fixture
def sent(monkeypatch, settings):
    """The wake-up messages, with the queue set."""
    settings.TASKS_WAKE_QUEUE_URL = QUEUE
    messages: list[dict] = []

    class Sqs:
        @staticmethod
        def send_message(**message):
            messages.append(message)

    monkeypatch.setattr(wake, "_sqs", lambda: Sqs)
    return messages


def later(row, **fields):
    type(row).objects.filter(pk=row.pk).update(**fields)
    row.refresh_from_db()
    return row


def lost(row):
    """Its session's lease ran out, on a computer this one cannot look at."""
    return later(row, lease_until=timezone.now() - timedelta(seconds=1), host=ELSEWHERE)


def a_review(n: int, **fields) -> AgenticReview:
    return make_review(head_sha=str(n) * 40, backend="fake", **fields)


# ---------------------------------------------------------------- places


def test_two_run_at_once_and_the_rest_wait(started):
    rows = [make_autofill() for _ in range(3)]
    for row in rows:
        tasks.submit(row)
    assert started == [["autofill_run", str(row.pk)] for row in rows[:2]]
    assert [row.is_waiting for row in rows] == [False, False, True]
    assert [row.attempts for row in rows] == [1, 1, 0]
    tasks.sweep()
    assert len(started) == 2


def test_an_autofill_goes_before_a_review_and_the_oldest_first(started):
    busy = [make_autofill() for _ in range(2)]
    tasks.sweep()
    started.clear()
    review = a_review(1)
    first, second = make_autofill(), make_autofill()
    later(first, created_at=timezone.now() - timedelta(minutes=5))
    for row in busy:
        later(row, status=SUCCEEDED, lease_until=None)
    tasks.sweep()
    assert started == [["autofill_run", str(first.pk)], ["autofill_run", str(second.pk)]]
    later(first, status=SUCCEEDED, lease_until=None)
    tasks.sweep()
    assert started[2:] == [["task_run", "review", str(review.pk)]]


def test_a_session_that_ends_gives_its_place_to_the_next(started, use_gateway, settings):
    settings.TASKS_AT_ONCE = 1
    use_gateway(hand_gateway())
    first, second = make_autofill(), make_autofill()
    tasks.submit(first)
    tasks.submit(second)
    assert second.is_waiting
    call_command("autofill_run", str(first.pk))
    first.refresh_from_db()
    assert first.status == SUCCEEDED and first.lease_until is None
    assert started == [["autofill_run", str(first.pk)], ["autofill_run", str(second.pk)]]


def test_the_background_sync_starts_what_waits(started):
    row = make_autofill()
    assert background.run_once(force=True) == "synced"
    assert started == [["autofill_run", str(row.pk)]]


def test_a_sweep_that_fails_does_not_stop_the_background_sync(monkeypatch, caplog):
    def broken():
        raise RuntimeError("no")

    monkeypatch.setattr(tasks, "sweep", broken)
    assert background.run_once(force=True) == "synced"
    assert "sweeping the background tasks failed" in caplog.text


def test_one_that_waited_an_hour_fails_and_says_so(started, settings):
    settings.TASKS_AT_ONCE = 0
    row = later(make_autofill(), created_at=timezone.now() - timedelta(minutes=61))
    autofills.expire_if_stale(row)
    assert (row.status, row.error) == (FAILED, tasks.NEVER_STARTED) and started == []


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="SQLite in memory has one connection to share"
)
@pytest.mark.django_db(transaction=True)
def test_workers_that_look_at_the_same_moment_give_out_no_more_than_the_places():
    for _ in range(6):
        make_autofill()
    ready = threading.Barrier(4)
    given = []

    def look():
        try:
            tasks.any_waiting()  # connects, so that the four really start together
            ready.wait(10)
            given.extend(row.pk for _, row in tasks.reserve())
        finally:
            connections.close_all()

    threads = [threading.Thread(target=look) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    close_old_connections()
    assert len(given) == len(set(given)) == 2
    assert Autofill.objects.filter(lease_until=None).count() == 4


# ---------------------------------------------------------------- lost sessions


def test_a_lost_session_starts_again_once_and_then_fails(started):
    row = make_autofill()
    tasks.submit(row)
    row = tasks.claim(Autofill, row.pk)
    tasks.RowTrace(row).add({"kind": "prep", "text": "Reading the pull request"})
    lost(row)
    tasks.sweep()
    row.refresh_from_db()
    assert started == [["autofill_run", str(row.pk)]] * 2
    assert (row.status, row.attempts, row.started_at) == (QUEUED, 2, None)
    assert row.recent_steps() == ["It was interrupted, so it starts again"]

    row = tasks.claim(Autofill, row.pk)
    lost(row)
    tasks.sweep()
    row.refresh_from_db()
    assert (row.status, row.error) == (FAILED, "It stopped before it finished.")
    assert len(started) == 2


def test_one_whose_process_died_before_it_began_starts_again(started, monkeypatch):
    row = make_autofill()
    tasks.submit(row)
    monkeypatch.setattr(tasks, "alive", lambda pid: False)
    tasks.settle_all()
    row.refresh_from_db()
    assert row.is_waiting and row.attempts == 1 and row.pid is None


def test_a_session_that_keeps_its_lease_is_left_alone(started):
    row = make_autofill()
    tasks.submit(row)
    row = later(tasks.claim(Autofill, row.pk), host=ELSEWHERE)
    before = later(row, lease_until=timezone.now() + timedelta(seconds=5)).lease_until
    assert tasks.renew(row)
    tasks.sweep()
    row.refresh_from_db()
    assert row.status == RUNNING and row.lease_until > before + timedelta(seconds=60)


def test_a_lease_renewed_while_it_is_looked_at_is_kept(started, monkeypatch):
    row = later(make_autofill(status=RUNNING, attempts=1), started_at=timezone.now())
    seen = lost(row)
    Autofill.objects.filter(pk=row.pk).update(lease_until=timezone.now() + tasks.LEASE)
    autofills.expire_if_stale(seen)
    assert seen.status == RUNNING and started == []


def test_one_that_runs_past_its_time_fails_and_is_not_tried_again(started):
    row = later(
        make_autofill(status=RUNNING, attempts=1),
        started_at=timezone.now() - autofills.STALE_AFTER - timedelta(seconds=1),
        lease_until=timezone.now() + tasks.LEASE,
    )
    tasks.sweep()
    row.refresh_from_db()
    assert (row.status, row.error) == (FAILED, autofills.STOPPED) and started == []


def test_one_started_by_the_release_before_the_queue_is_left_to_end(started):
    row = later(make_autofill(status=RUNNING, pid=99, host=ELSEWHERE), started_at=timezone.now())
    tasks.sweep()
    row.refresh_from_db()
    assert row.status == RUNNING and row.lease_until is None
    make_autofill()
    make_autofill()
    tasks.sweep()
    assert len(started) == 2  # nor does it take a place


def test_a_session_that_lost_its_row_changes_nothing_more():
    row = make_autofill()
    first = tasks.claim(Autofill, row.pk)
    lost(Autofill.objects.get(pk=row.pk))
    tasks.settle_all()
    second = tasks.claim(Autofill, row.pk)
    assert first.started_at != second.started_at
    assert not tasks.renew(first)
    with pytest.raises(tasks.Lost):
        tasks.RowTrace(first).add({"kind": "prep", "text": "Still here"})
    with pytest.raises(tasks.Lost):
        tasks.finish(first, FAILED, error="The first one's")
    tasks.finish(second, SUCCEEDED, values={"pump": "faketandem"})
    row.refresh_from_db()
    assert (row.status, row.error, row.values) == (SUCCEEDED, "", {"pump": "faketandem"})


def test_a_lost_session_ends_quietly_and_its_model_with_it(
    use_gateway, monkeypatch, settings, caplog
):
    gateway = use_gateway(hand_gateway())
    monkeypatch.setattr(gateway, "download_tarball", lambda *args: None, raising=False)
    monkeypatch.setattr("autofill.context.write_code", lambda *args, **kw: _Code())
    monkeypatch.setattr(model_backends.shutil, "which", lambda name, **_: "/opt/bin/claude")
    stopped = []
    monkeypatch.setattr(model_backends, "_stop", lambda process, _: stopped.append(process.pid))
    row = make_autofill(backend="claude")

    class Stolen(FakeClaude):
        def __init__(self, args, **kwargs):
            super().__init__(args, **kwargs)
            lost(Autofill.objects.get(pk=row.pk))
            tasks.settle_all()

    init = '{"type": "system", "subtype": "init", "model": "claude-opus-5-5"}\n'
    monkeypatch.setattr(model_backends.subprocess, "Popen", Stolen.playing([init]))
    autofills.run_autofill(row.pk)
    row.refresh_from_db()
    assert row.is_waiting and row.error == ""
    assert stopped == [4242]
    assert "was given to another session" in caplog.text


class _Code:
    size, removed = 1, ()


def test_a_running_session_renews_its_lease(monkeypatch):
    renewed = threading.Event()
    monkeypatch.setattr(tasks, "RENEW_SECONDS", 0.01)
    monkeypatch.setattr(tasks, "renew", lambda row: renewed.set() or True)
    row = tasks.claim(Autofill, make_autofill().pk)
    with tasks.holding(row):
        assert renewed.wait(5)
    assert not [t for t in threading.enumerate() if t.name == "task-lease"]


# ---------------------------------------------------------------- the review's comment


def test_a_review_run_twice_posts_its_comment_once(use_gateway, monkeypatch):
    """The first session loses its row as it ends, after the model answered: only the second,
    whose result is the one saved, posts."""
    use_gateway(hand_gateway())
    posted = []
    monkeypatch.setattr(comment, "post", lambda review, url: posted.append(review.attempts))
    review = make_review(backend="fake", post_comment=True, attempts=1)
    real = tasks.finish

    def taken_away_first(row, status, **fields):
        if row.attempts == 1:
            lost(AgenticReview.objects.get(pk=row.pk))
            tasks.settle_all()
        real(row, status, **fields)

    monkeypatch.setattr(tasks, "finish", taken_away_first)
    reviews.run_review(review.pk)
    review.refresh_from_db()
    assert review.is_waiting and review.record == {} and posted == []

    ((_, again),) = tasks.reserve()
    reviews.run_review(again.pk)
    review.refresh_from_db()
    assert review.status == SUCCEEDED, review.error
    assert posted == [2]
    # and nothing starts a finished one again
    reviews.run_review(review.pk)
    tasks.sweep()
    assert posted == [2]


# ---------------------------------------------------------------- the wake-up message


def test_with_a_queue_asking_sends_one_empty_message_and_starts_no_process(sent, started):
    row = make_autofill()
    tasks.submit(row)
    assert sent == [{"QueueUrl": QUEUE, "MessageBody": "wake"}] and started == []
    row.refresh_from_db()
    assert row.is_waiting


def test_a_row_that_still_waits_sends_another_at_most_once_a_minute(sent):
    make_autofill()
    tasks.sweep()
    tasks.sweep()
    assert len(sent) == 1


def test_nothing_waiting_sends_nothing(sent):
    tasks.sweep()
    assert sent == []


def test_a_message_that_cannot_be_sent_leaves_the_row_waiting(settings, monkeypatch, caplog):
    settings.TASKS_WAKE_QUEUE_URL = QUEUE

    def unreachable():
        raise ConnectionError("a host nobody should read in the log")

    monkeypatch.setattr(wake, "_sqs", unreachable)
    row = make_autofill()
    tasks.submit(row)
    row.refresh_from_db()
    assert row.is_waiting
    assert "the worker's wake-up was not sent: ConnectionError" in caplog.text
    assert "nobody should read" not in caplog.text


def test_without_a_queue_no_client_is_made(monkeypatch):
    monkeypatch.setattr(wake, "_sqs", lambda: pytest.fail("no client without a queue"))
    wake.send()
    wake.again()


# ---------------------------------------------------------------- the worker


@pytest.fixture
def inline_pool(monkeypatch):
    """The worker's threads, run there and then: a test's rows are its own connection's."""

    class Pool:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, work, *args):
            done = Future()
            done.set_result(work(*args))
            return done

    monkeypatch.setattr(worker, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(worker.connections, "close_all", lambda: None)


@pytest.fixture
def woken(settings, inline_pool, sent):
    settings.TASK_WORKER = True
    settings.ROOT_URLCONF = "osaid_review.urls_worker"
    settings.MIDDLEWARE = [m for m in settings.MIDDLEWARE if not m.startswith("accounts.")]
    client = Client(enforce_csrf_checks=True)
    return lambda: client.post("/_worker/run")


def test_the_worker_runs_everything_that_waits(woken, use_gateway, started, sent):
    use_gateway(hand_gateway())
    rows = [make_autofill() for _ in range(3)]
    rows.append(make_review(backend="fake"))
    response = woken()
    assert response.status_code == 204 and response.content == b""
    for row in rows:
        row.refresh_from_db()
        assert (row.status, row.attempts) == (SUCCEEDED, 1), row.error
    assert started == [] and sent == []
    assert woken().status_code == 204  # nothing left: a second message finds no work


def test_the_worker_takes_up_what_the_last_one_lost(woken, use_gateway):
    use_gateway(hand_gateway())
    row = lost(make_autofill(status=RUNNING, attempts=1))
    woken()
    row.refresh_from_db()
    assert (row.status, row.attempts) == (SUCCEEDED, 2)


def test_a_session_that_crashes_does_not_stop_the_others(woken, monkeypatch, caplog):
    ran = []

    def crash(row_id):
        ran.append(row_id)
        Autofill.objects.filter(pk=row_id).update(status=FAILED, lease_until=None)
        raise RuntimeError("out of memory, say")

    from dataclasses import replace

    monkeypatch.setitem(tasks._TYPES, "autofill", replace(tasks.get("autofill"), run=crash))
    rows = [make_autofill() for _ in range(3)]
    assert woken().status_code == 204
    assert ran == [row.pk for row in rows]
    assert f"autofill {rows[0].pk} crashed: RuntimeError" in caplog.text


def test_the_worker_starts_nothing_the_request_could_not_see_end(
    woken, use_gateway, sent, settings
):
    """Past that point it asks for another message instead."""
    settings.TASK_TIMEOUT_SECONDS = 60
    use_gateway(hand_gateway())
    for _ in range(3):
        make_autofill()
    woken()
    assert Autofill.objects.filter(status=SUCCEEDED).count() == 2
    assert Autofill.objects.filter(status=QUEUED).count() == 1
    assert len(sent) == 1


def test_a_second_message_waits_for_the_first(monkeypatch, rf):
    now, most = [], []

    def drain():
        now.append(1)
        most.append(len(now))
        time.sleep(0.05)
        now.pop()
        return 0

    monkeypatch.setattr(worker, "drain", drain)
    calls = [threading.Thread(target=worker.run, args=(rf.post("/_worker/run"),)) for _ in range(3)]
    for call in calls:
        call.start()
    for call in calls:
        call.join()
    assert most == [1, 1, 1]


def test_the_web_app_has_no_worker_route(client):
    assert client.post("/_worker/run").status_code != 204


WORKER = """
import django
django.setup()
from django.conf import settings
from django.test import Client
from tasks import worker
worker.drain = lambda: 0
settings.SECURE_SSL_REDIRECT = True
ask = lambda host, path, method="post": getattr(Client(HTTP_HOST=host), method)(path).status_code
inside = "a-container.a-namespace.svc.cluster.local"
print(
    ask(inside, "/_worker/run"),
    ask(inside, "/_worker/run", "get"),
    ask(inside, "/healthz", "get"),
    ask("elsewhere.example", "/_worker/run"),
    getattr(Client(HTTP_HOST=inside), "get")("/", secure=True).status_code,
)
"""


def test_the_worker_container_answers_the_trigger_and_nothing_else():
    """In a fresh interpreter, as `deploy/entrypoint.sh worker` starts it."""
    done = subprocess.run(
        [sys.executable, "-c", WORKER],
        cwd=Path(__file__).resolve().parent.parent,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "osaid_review.settings_test"}
        | {"TASK_WORKER": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split()[-5:] == ["204", "405", "200", "400", "404"]


def test_the_migrations_are_up_to_date_with_the_models():
    call_command("makemigrations", "autofill", "reviews", check=True, dry_run=True)
