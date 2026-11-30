"""The personal limit: `max_per_user` starts in any `limit_hours` hours (24 if not said)."""

from dataclasses import replace
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from registry import describe
from registry.loader import load_text
from registry.model import window_words
from runs import limits
from runs.models import TestRun
from tests.follow_helpers import make_pull, make_run
from tests.pulls_helpers import FORKS_ON, body
from tests.runs_helpers import age


def simulator():
    return load_text(FORKS_ON).project("trio").strategy("simulator")


def actions(**changes):
    return replace(simulator().runner("actions"), **changes)


@pytest.fixture
def person(db):
    return get_user_model().objects.create_user("window-tester")


def started(person, hours_ago: float, **kwargs) -> TestRun:
    run = make_run(person, make_pull(), **kwargs)
    age(run, hours=hours_ago)
    run.refresh_from_db()
    return run


# ---------------------------------------------------------------- the shipped config


def test_the_shipped_trio_and_loop_runners_allow_6_tests_in_6_hours():
    from registry import get_registry

    registry = get_registry()
    for project in ("trio", "loop"):
        for runner in registry.project(project).strategy("simulator").runners:
            if runner.key in ("actions", "local"):
                assert (runner.max_per_user, runner.limit_hours) == (6, 6)


def test_a_runner_that_does_not_say_has_24_hours():
    registry = load_text(FORKS_ON.replace("limit_hours = 6\n", ""))
    assert {r.limit_hours for r in registry.project("trio").strategy("simulator").runners} == {24}


# ---------------------------------------------------------------- counting


def test_a_6_hour_window_counts_a_start_5_hours_ago_but_not_one_7_hours_ago(person):
    started(person, 7)
    five = started(person, 5)
    status = limits.status(person, simulator(), actions(max_per_user=2, limit_hours=6))
    assert status.counted == (five,)
    assert status.left == 1 and not status.used_up


def test_next_available_is_the_oldest_counted_start_plus_the_window(person):
    started(person, 7)
    oldest = started(person, 5)
    started(person, 2)
    status = limits.status(person, simulator(), actions(max_per_user=2, limit_hours=6))
    assert status.used_up and len(status.counted) == 2
    assert status.next_available == oldest.created_at + timedelta(hours=6)
    # with a third counted start, it is the one that makes room, not the oldest
    started(person, 1)
    status = limits.status(person, simulator(), actions(max_per_user=2, limit_hours=6))
    assert status.next_available == status.counted[1].created_at + timedelta(hours=6)


def test_a_start_7_hours_ago_still_counts_with_the_default_of_24(person):
    started(person, 7)
    started(person, 23)
    started(person, 25)
    status = limits.status(person, simulator(), actions(max_per_user=3, limit_hours=24))
    assert len(status.counted) == 2


def test_a_start_that_could_not_start_does_not_count(person):
    started(person, 1, state="start_failed")
    assert not limits.status(person, simulator(), actions()).counted


# ---------------------------------------------------------------- the words


def status_of(hours, used=0, max_per_user=6):
    now = timezone.now()
    counted = tuple(
        TestRun(created_at=now - timedelta(minutes=10 * (used - n))) for n in range(used)
    )
    return limits.LimitStatus(
        label="Simulator test", max_per_user=max_per_user, limit_hours=hours, counted=counted
    )


def test_the_line_says_today_for_24_hours_and_the_window_otherwise():
    assert status_of(24, used=2).line == "You have 4 of 6 Simulator tests left today"
    assert status_of(6, used=2).line == "You have 4 of 6 Simulator tests left (6 every 6 hours)"
    assert status_of(1, used=0).line == "You have 6 of 6 Simulator tests left (6 every hour)"
    assert status_of(72, 1, 1).line == "You have 0 of 1 Simulator test left (1 every 72 hours)"


def test_the_used_up_message_names_the_hours_of_the_window():
    day = status_of(24, used=6).used_up_message
    assert day.startswith("You have started 6 Simulator tests in the last 24 hours. Your next")
    six = status_of(6, used=6).used_up_message
    assert six.startswith("You have started 6 Simulator tests in the last 6 hours. Your next one")
    assert "is available at" in six
    one = status_of(1, used=1, max_per_user=1).used_up_message
    assert one.startswith("You have started 1 Simulator test in the last hour.")


def test_the_window_in_words():
    assert [window_words(h) for h in (24, 6, 1, 48, 168)] == [
        "per day",
        "every 6 hours",
        "every hour",
        "every 48 hours",
        "every 168 hours",
    ]


def test_the_strategies_page_card_says_the_window():
    assert describe.runner_card(actions()).limits == "6 per person every 6 hours"
    assert describe.runner_card(actions(limit_hours=24)).limits == "6 per person per day"
    assert describe.runner_card(actions(limit_hours=1)).limits == "6 per person every hour"
    assert describe.runner_card(actions(limit_hours=12)).limits == "6 per person every 12 hours"


def test_the_strategies_page_shows_the_shipped_windows(local_client):
    html = body(local_client.get("/strategies/"))
    assert "<dt>Limits</dt><dd>6 per person every 6 hours</dd>" in html
    assert "per person per day" not in html  # the shipped runners all count 6 hours


# ---------------------------------------------------------------- check_config


def write(tmp_path, *swaps):
    from tests.test_registry_loader import BASE

    text = BASE
    for old, new in swaps:
        assert old in text, old
        text = text.replace(old, new, 1)
    path = tmp_path / "projects.toml"
    path.write_text(text)
    return str(path)


def with_hours(value):
    return ("max_per_user = 3", f"max_per_user = 3\nlimit_hours = {value}")


def refused(tmp_path, *swaps) -> str:
    with pytest.raises(CommandError) as raised:
        call_command("check_config", write(tmp_path, *swaps))
    return str(raised.value)


@pytest.mark.parametrize("value", ["1", "6", "24", "168"])
def test_check_config_accepts_limit_hours_from_1_to_168(tmp_path, value, capsys):
    call_command("check_config", write(tmp_path, with_hours(value)))
    assert "OK" in capsys.readouterr().out


def test_check_config_refuses_the_old_key_and_says_what_it_became(tmp_path):
    message = refused(tmp_path, ("max_per_user = 3", "max_per_user_per_day = 3"))
    assert "max_per_user_per_day" in message
    assert 'renamed to "max_per_user"' in message and '"limit_hours"' in message
    assert "unknown key" not in message


@pytest.mark.parametrize("value", ["0", "169", "-1", "1.5", '"6"', "true"])
def test_check_config_refuses_limit_hours_out_of_range_or_not_whole(tmp_path, value):
    message = refused(tmp_path, with_hours(value))
    assert "limit_hours: must be a whole number, from 1 to 168" in message
