"""How many runs may go at once, and how many one person may start in a day.

How many run at once depends on where they run, not on the runner's settings:

- GitHub Actions (and any driver whose machines are elsewhere): no limit here. GitHub queues the
  runs itself.
- This computer (a driver that `runs_here`): one test at a time, counted across every project and
  strategy, because they all share one machine. Any active run of a runner whose driver runs
  here blocks starting another. A run the local stand-in executed in its place (offline mode)
  counts too: its snapshot keeps the runner's own driver, so offline mode shows the rule working.

"Active" is starting, queued or in progress. `max_per_user_per_day` belongs to a strategy's runner
and counts what one person started that way in the last 24 hours, not counting runs that could
not start (nothing ran). An active run of the same pull request, run the same way with the same
form values, is not started twice.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Q
from django.utils import timezone

from pulls.text import clock_time
from registry.model import Runner, Strategy

from . import stale
from .execution import here_driver_keys, runs_here
from .models import ACTIVE_STATES, START_FAILED, TestRun

WINDOW = timedelta(hours=24)
HERE_FREE = "This computer is free"
HERE_BUSY = "Busy: a test is already running on this computer"


def on_this_computer() -> tuple[TestRun, ...]:
    """The active runs that use this computer, oldest first: those executed by a driver that runs
    here, and those its runner meant to run here that the stand-in executed instead."""
    stale.expire_all()  # a run stuck in "starting" must not keep the computer busy for good
    return _active_here()


def _active_here() -> tuple[TestRun, ...]:
    keys = here_driver_keys()
    if not keys:
        return ()
    return tuple(
        TestRun.objects.filter(state__in=ACTIVE_STATES)
        .filter(Q(driver_used__in=keys) | Q(strategy_snapshot__driver__in=keys))
        .order_by("created_at", "id")
    )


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


@dataclass(frozen=True)
class LimitStatus:
    label: str
    max_per_user: int
    here: bool = False  # the runner runs on this computer, so one test at a time
    active: tuple[TestRun, ...] = field(default=())  # for a runner here: the runs using it
    counted: tuple[TestRun, ...] = field(default=())

    @property
    def busy(self) -> bool:
        return self.here and bool(self.active)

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
        return f"{HERE_BUSY}."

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
    stale.expire_all()  # a run stuck in "starting" is given up on before anything is counted
    here = runs_here(runner.driver)
    return LimitStatus(
        label=strategy.label,
        max_per_user=runner.max_per_user_per_day,
        here=here,
        active=_active_here() if here else (),
        counted=tuple(_counted_today(user, strategy.project_key, strategy.key, runner.key)),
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
