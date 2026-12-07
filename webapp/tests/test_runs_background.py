"""The background sync of the active runs (runs.background): which runs a pass asks about, what it
saves, the lease shared by the workers, and the thread. A driver whose answers the test chooses."""

from datetime import timedelta

import pytest
from django.utils import timezone

from adapters.base import Result
from drivers.base import Status
from housekeeping.models import Fact
from runs import background, sync
from runs.models import COMPLETED, IN_PROGRESS, QUEUED, START_FAILED, STARTING, TestRun
from tests.follow_helpers import make_pull, make_run, scripted, synced

pytestmark = pytest.mark.django_db


@pytest.fixture
def me(django_user_model):
    return django_user_model.objects.create(username="someone")


@pytest.fixture
def pair():
    with scripted() as pair:
        yield pair


def asked(driver) -> list[int]:
    return [call[1] for call in driver.calls if call[0] == "sync"]


# ---------------------------------------------------------------- one pass


def test_a_pass_brings_a_run_nobody_opened_up_to_date(me, pair):
    """A run that ended while nobody looked (as run 14 did) is saved as ended, so the API and the
    MCP tools, which read the database, say so."""
    driver, adapter = pair
    run = make_run(me, state=QUEUED)
    assert run.synced_at is None
    driver.status = Status(state=COMPLETED, conclusion="success")
    adapter.result = Result(verdict="works", summary="All good")
    assert background.run_once() == "synced"
    run.refresh_from_db()
    assert run.state == COMPLETED and run.conclusion == "success"
    assert run.synced_at is not None
    assert run.results_state == "stored" and run.verdict == "works"  # its result collected


def test_a_pass_asks_only_about_active_runs_whose_answer_is_old(me, pair):
    driver, _ = pair
    old = synced(make_run(me, make_pull(number=9201), state=IN_PROGRESS), 60)
    never = make_run(me, make_pull(number=9202), state=QUEUED)
    fresh = synced(make_run(me, make_pull(number=9203), state=QUEUED), 3)
    synced(make_run(me, make_pull(number=9204), state=COMPLETED, conclusion="failure"), 3600)
    make_run(me, make_pull(number=9205), state=STARTING)
    assert background.run_once() == "synced"
    # never asked first, then the oldest answer; a fresh one, a finished one and one not yet
    # handed to its driver are left alone
    assert asked(driver) == [never.pk, old.pk]
    assert fresh.pk not in asked(driver)


def test_a_pass_gives_up_on_a_run_that_never_got_past_starting(me, pair):
    run = make_run(me, state=STARTING)
    TestRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(hours=1))
    background.run_once()
    run.refresh_from_db()
    assert run.state == START_FAILED


def test_a_pass_collects_a_result_never_collected(me, pair):
    _, adapter = pair
    adapter.result = Result(verdict="works")
    run = synced(make_run(me, state=COMPLETED, conclusion="success"), 3600)
    assert run.results_state == "pending"
    background.run_once()
    run.refresh_from_db()
    assert run.results_state == "stored" and adapter.calls == 1


def test_a_driver_that_cannot_answer_leaves_the_run_as_it_was(me, pair):
    driver, _ = pair
    driver.error = RuntimeError("GitHub is down")
    run = make_run(me, state=QUEUED)
    assert background.run_once() == "synced"
    run.refresh_from_db()
    assert run.state == QUEUED and run.synced_at is None
    assert sync.check_failed(run)  # not asked again for a few seconds, by a page either
    lease = Fact.objects.get(name=background.RUNNING)
    assert lease.value == ""  # the lease is free


def test_a_pass_records_when_it_finished_and_frees_the_lease(me, pair):
    assert background.run_once() == "synced"
    done = Fact.objects.get(name=background.DONE)
    assert timezone.now() - done.checked_at < timedelta(seconds=5)
    running = Fact.objects.get(name=background.RUNNING)
    assert running.value == "" and running.checked_at < timezone.now()


# ---------------------------------------------------------------- the workers share the work


def test_a_pass_soon_after_another_is_skipped_unless_forced(me, pair):
    driver, _ = pair
    assert background.run_once() == "synced"
    make_run(me, state=QUEUED)
    assert background.run_once() == "fresh"
    assert asked(driver) == []
    assert background.run_once(force=True) == "synced"
    assert len(asked(driver)) == 1


def test_a_pass_after_an_interval_runs(me, pair, settings):
    settings.RUN_BACKGROUND_SYNC_SECONDS = 30
    assert background.run_once() == "synced"
    Fact.objects.filter(name=background.DONE).update(
        checked_at=timezone.now() - timedelta(seconds=26)
    )
    assert background.run_once() == "synced"


def test_a_pass_while_another_holds_the_lease_is_skipped(me, pair):
    driver, _ = pair
    make_run(me, state=QUEUED)
    Fact.objects.create(
        name=background.RUNNING,
        value="another-worker",
        checked_at=timezone.now() + timedelta(minutes=2),
    )
    assert background.run_once(force=True) == "busy"
    assert asked(driver) == []
    # a lease its holder never gave back (the worker died) runs out
    Fact.objects.filter(name=background.RUNNING).update(
        checked_at=timezone.now() - timedelta(seconds=1)
    )
    assert background.run_once(force=True) == "synced"
    assert len(asked(driver)) == 1


def test_a_crashed_pass_gives_the_lease_back(me, pair, monkeypatch):
    def broken():
        raise RuntimeError("a bug")

    monkeypatch.setattr(background, "due", broken)
    with pytest.raises(RuntimeError):
        background.run_once()
    assert Fact.objects.get(name=background.RUNNING).value == ""
    assert not Fact.objects.filter(name=background.DONE, value__gt="").exists()


# ---------------------------------------------------------------- the thread


@pytest.fixture
def no_thread(monkeypatch):
    monkeypatch.setattr(background, "_thread", None)
    monkeypatch.setattr(background, "_thread_pid", None)


def test_the_thread_starts_once_per_process(no_thread, monkeypatch):
    every = []
    monkeypatch.setattr(background, "_run_forever", lambda seconds: every.append(seconds))
    monkeypatch.setattr(background.threading.Thread, "is_alive", lambda self: True)
    assert background.start() is True
    background._thread.join()
    assert every == [30.0]  # RUN_BACKGROUND_SYNC_SECONDS
    assert background.running() is True
    assert background.start() is False


def test_switched_off_no_thread_starts(no_thread, settings):
    settings.RUN_BACKGROUND_SYNC = False
    assert background.start() is False
    assert background.running() is False
