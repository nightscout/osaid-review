"""A run stuck in "starting" (the process died while sending the request) is given up on after
RUN_START_TIMEOUT_SECONDS, so it stops keeping this computer busy."""

import json

import pytest

from registry import get_registry
from runs import limits, stale
from runs.models import START_FAILED, START_UNFINISHED, STARTING, TestRun
from tests.follow_helpers import make_pull, make_run, scripted, snapshot
from tests.runs_helpers import age


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


def test_a_run_that_stayed_starting_becomes_could_not_start_when_its_page_is_opened(
    client, me, fake_pair
):
    run = make_run(me, state=STARTING)
    age(run, minutes=11)
    page = client.get(run.path).content.decode()
    run.refresh_from_db()
    assert run.state == START_FAILED and run.failure_reason == START_UNFINISHED
    assert "Could not start" in page
    assert "The request to start did not finish. Check the strategy&#x27;s own page" in page
    # it may have run: the page does not say that nothing did
    assert "Nothing ran" not in page


def test_a_run_still_within_the_ten_minutes_is_left_alone(client, me, fake_pair):
    run = make_run(me, state=STARTING)
    age(run, minutes=9)
    client.get(run.path)
    run.refresh_from_db()
    assert run.state == STARTING


def test_a_held_demo_run_is_never_given_up_on(client, me, fake_pair):
    run = make_run(me, state=STARTING, driver_state={"hold": True})
    age(run, days=3)
    client.get(run.path)
    client.get("/runs/")
    run.refresh_from_db()
    assert run.state == STARTING


def test_the_timeout_is_a_setting(client, me, fake_pair, settings):
    settings.RUN_START_TIMEOUT_SECONDS = 60
    run = make_run(me, state=STARTING)
    age(run, minutes=2)
    client.get(run.path)
    run.refresh_from_db()
    assert run.state == START_FAILED


def test_the_status_address_ends_the_wait_so_the_page_swaps_to_the_result(client, me, fake_pair):
    run = make_run(me, state=STARTING)
    age(run, minutes=30)
    data = json.loads(client.get(f"{run.path}status.json").content)
    assert data["state"] == START_FAILED and data["done"] is True


def test_the_runs_list_gives_up_on_it_too(client, me, fake_pair):
    run = make_run(me, state=STARTING)
    age(run, minutes=30)
    client.get("/runs/")
    run.refresh_from_db()
    assert run.state == START_FAILED


def test_a_stuck_run_stops_keeping_this_computer_busy(me, fake_pair):
    for number in (9101, 9102):
        stuck = make_run(
            me,
            make_pull(number=number),
            state=STARTING,
            runner_key="local",
            strategy_snapshot=snapshot(driver="local_process"),
        )
        age(stuck, minutes=15)
    assert limits.on_this_computer() == ()
    assert stale.expire_all() == 0  # nothing left to do
    assert TestRun.objects.filter(state=START_FAILED).count() == 2


def test_a_run_that_moved_on_meanwhile_is_not_overwritten(me, fake_pair):
    run = make_run(me, state=STARTING)
    age(run, minutes=15)
    TestRun.objects.filter(pk=run.pk).update(state="queued")  # another request got it started
    assert stale.expire(run) is False
    run.refresh_from_db()
    assert run.state == "queued"


def test_the_shipped_runner_on_this_computer_is_freed_by_the_same_rule(me):
    strategy = get_registry().project("trio").strategy("simulator")
    stuck = make_run(
        me, state=STARTING, runner_key="local", strategy_snapshot=snapshot(driver="local_process")
    )
    age(stuck, minutes=15)
    status = limits.status(me, strategy, strategy.runner("local"))
    assert status.active == () and not status.busy
