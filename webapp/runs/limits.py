"""How many runs a way of running a test takes at once, and how many one person may start in a
day.

Both limits belong to a strategy's runner (GitHub Actions has machines of its own; this computer
is one machine) and are counted from the saved runs of that strategy and runner. `max_active`
counts runs that are starting, queued or in progress, across everybody. `max_per_user_per_day`
counts what one person started in the last 24 hours, not counting runs that could not start
(nothing ran). An active run of the same pull request, run the same way with the same form
values, is not started twice.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone

from pulls.text import clock_time
from registry.model import Runner, Strategy

from . import stale
from .models import ACTIVE_STATES, START_FAILED, TestRun

WINDOW = timedelta(hours=24)
_NUMBER_WORDS = (
    "No",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
)


def active_runs(project_key: str, strategy_key: str, runner_key: str) -> list[TestRun]:
    stale.expire_all()  # a run stuck in "starting" must not hold a slot for good
    return list(
        TestRun.objects.filter(
            project_key=project_key,
            strategy_key=strategy_key,
            runner_key=runner_key,
            state__in=ACTIVE_STATES,
        ).order_by("created_at", "id")
    )


def active_count(project_key: str, strategy_key: str, runner_key: str) -> int:
    stale.expire_all()
    return TestRun.objects.filter(
        project_key=project_key,
        strategy_key=strategy_key,
        runner_key=runner_key,
        state__in=ACTIVE_STATES,
    ).count()


def _counted_today(user: Any, project_key: str, strategy_key: str, runner_key: str):
    """What the person started in the last 24 hours that counts, oldest first."""
    return list(
        TestRun.objects.filter(
            requested_by=user,
            project_key=project_key,
            strategy_key=strategy_key,
            runner_key=runner_key,
            created_at__gt=timezone.now() - WINDOW,
        )
        .exclude(state=START_FAILED)
        .order_by("created_at", "id")
    )


def _plural(noun: str, count: int) -> str:
    return noun if count == 1 else f"{noun}s"


def _number(count: int) -> str:
    return _NUMBER_WORDS[count] if count < len(_NUMBER_WORDS) else str(count)


@dataclass(frozen=True)
class LimitStatus:
    label: str
    max_active: int
    max_per_user: int
    active: tuple[TestRun, ...] = field(default=())
    counted: tuple[TestRun, ...] = field(default=())

    @property
    def busy(self) -> bool:
        return len(self.active) >= self.max_active

    @property
    def used_up(self) -> bool:
        return len(self.counted) >= self.max_per_user

    @property
    def left(self) -> int:
        return max(0, self.max_per_user - len(self.counted))

    @property
    def next_available(self) -> datetime | None:
        """When the person's oldest counted run falls out of the 24 hours, freeing a start."""
        if not self.used_up:
            return None
        return self.counted[len(self.counted) - self.max_per_user].created_at + WINDOW

    @property
    def line(self) -> str:
        """ "You have 4 of 6 Simulator tests left today" """
        noun = _plural(self.label, self.max_per_user)
        return f"You have {self.left} of {self.max_per_user} {noun} left today"

    @property
    def busy_message(self) -> str:
        count = len(self.active)
        return (
            f"{_number(count)} {_plural(self.label, count)} "
            f"{'is' if count == 1 else 'are'} running, which is the most its machines take at once."
        )

    @property
    def used_up_message(self) -> str:
        count = len(self.counted)
        message = f"You have started {count} {_plural(self.label, count)} in the last 24 hours."
        when = self.next_available
        return f"{message} Your next one is available at {clock_time(when)}." if when else message

    @property
    def blocked(self) -> str:
        """Why nothing can be started now ("" when something can)."""
        if self.busy:
            return self.busy_message
        if self.used_up:
            return self.used_up_message
        return ""


def status(user: Any, strategy: Strategy, runner: Runner) -> LimitStatus:
    keys = (strategy.project_key, strategy.key, runner.key)
    return LimitStatus(
        label=strategy.label,
        max_active=runner.max_active,
        max_per_user=runner.max_per_user_per_day,
        active=tuple(active_runs(*keys)),
        counted=tuple(_counted_today(user, *keys)),
    )


def duplicate_of(
    pull_id: int, project_key: str, strategy_key: str, runner_key: str, values: dict
) -> TestRun | None:
    """An active run of this pull request, with this strategy and runner, that was asked for with
    exactly these form values."""
    for run in TestRun.objects.filter(
        pull_id=pull_id,
        project_key=project_key,
        strategy_key=strategy_key,
        runner_key=runner_key,
        state__in=ACTIVE_STATES,
    ).order_by("created_at", "id"):
        if run.field_values == values:
            return run
    return None
