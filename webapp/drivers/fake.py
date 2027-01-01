"""A driver with no network: it walks a run through its states on a timer and yields a canned
result. It powers offline local development (the one mode that fakes runs) and the tests.

Everything it needs is in the run's `driver_state` (it keeps nothing of its own):

    outcome   how the run should end: works, partial, broken, inconclusive, no-verdict, failed or
              could-not-start (the default is works)
    started   when `start` ran, in seconds since the epoch
    advance   whole steps added by hand (the `advance_run` command)
    unreachable  when true, asking about the run fails (demo data: "Could not check just now")
    hold      when true, the run stays where `advance` has put it and the clock does not move it
              (seeded demo runs: they stay in the state they were seeded in)
    step_seconds  optional list: how long each completed step took, in seconds
    cancelled whether `cancel` was called, and `cancelled_tick` how far the run had got

The run is queued for one tick, then in progress through each step, one tick per step, then
completed. A tick is settings.FAKE_DRIVER_STEP_SECONDS (5 by default) of real time, or one
`advance`.
"""

import dataclasses
import re
import time
import tomllib
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from .artifacts import DirectoryArtifactSource
from .base import (
    ArtifactSource,
    Run,
    Runner,
    Started,
    Status,
    Step,
    Strategy,
    register_driver,
)

OUTCOMES = (
    "works",
    "partial",
    "broken",
    "inconclusive",
    "no-verdict",
    "failed",
    "could-not-start",
    "timed-out",
    "report-only",  # demo data: a result with a report and no verdict
)
DEFAULT_OUTCOME = "works"
# Simulated: what a refused request reads like
COULD_NOT_START = "GitHub answered 422. Nothing ran."
_ADAPTER_KEY = re.compile(r"[a-z0-9_]+")


def now() -> float:
    """The clock the stand-in goes by (a function so tests can move it)."""
    return time.time()


def step_seconds() -> float:
    return max(0.001, float(getattr(settings, "FAKE_DRIVER_STEP_SECONDS", 5)))


@lru_cache(maxsize=4)
def _steps_file(path: str, mtime: int) -> dict:
    with Path(path).open("rb") as handle:
        return tomllib.load(handle)


def step_names(project_key: str, strategy_key: str) -> list[str]:
    """The names of the steps of a strategy's stand-in runs."""
    path = Path(getattr(settings, "FAKE_RUNS_FILE", ""))
    try:
        data = _steps_file(str(path), path.stat().st_mtime_ns)
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    names = data.get("strategies", {}).get(f"{project_key}.{strategy_key}")
    if not names:
        names = data.get("default") or ["Run"]
    return [str(name) for name in names]


def _when(moment: float | None) -> datetime | None:
    return datetime.fromtimestamp(moment, UTC) if moment else None


def _status(**values) -> Status:
    """A Status with the fields this version of it has (the times are optional)."""
    known = {field.name for field in dataclasses.fields(Status)}
    return Status(**{key: value for key, value in values.items() if key in known})


def _failing_step(names: list[str]) -> int:
    """The step a failing run breaks at: the one that builds, else the third (or last)."""
    for index, name in enumerate(names):
        if "build" in name.lower():
            return index
    return min(2, len(names) - 1)


def _step_time(timings, index: int) -> int:
    """How long a stand-in step takes: as the run says, else longer the later it comes."""
    if isinstance(timings, list) and index < len(timings):
        return int(timings[index])
    return 5 * (index + 1)


class FakeDriver:
    key = "fake"
    label = "Stand-in"
    capabilities = frozenset({"steps", "cancel"})
    config_keys: dict[str, bool] = {}
    needs_connection = False
    executes = True
    runs_here = False

    def validate(self, strategy: Strategy, runner: Runner) -> None:
        return None

    @staticmethod
    def _outcome(run: Run) -> str:
        outcome = run.driver_state.get("outcome", DEFAULT_OUTCOME)
        return outcome if outcome in OUTCOMES else DEFAULT_OUTCOME

    def start(self, run: Run, inputs: dict[str, str]) -> Started:
        if self._outcome(run) == "could-not-start":
            return Started(failure=COULD_NOT_START)
        run.driver_state["started"] = now()
        run.driver_state.setdefault("advance", 0)
        return Started(external_id=f"fake-{run.pk}", url=None)

    def _tick(self, run: Run) -> int:
        state = run.driver_state
        if state.get("cancelled"):
            return int(state.get("cancelled_tick", 0))
        pushed = int(state.get("advance", 0))
        if state.get("hold"):
            return pushed
        elapsed = max(0.0, now() - float(state.get("started", now())))
        return int(elapsed // step_seconds()) + pushed

    def sync(self, run: Run) -> Status:
        state = run.driver_state
        if state.get("unreachable"):
            raise OSError("The stand-in was told it cannot be reached.")
        names = step_names(run.project_key, run.strategy_key)
        count = len(names)
        tick = self._tick(run)
        cancelled = bool(state.get("cancelled"))
        outcome = self._outcome(run)
        failing = _failing_step(names) if outcome in ("failed", "timed-out") else None

        # `current` is the step in progress (0-based), `count` once they are all done
        current = min(max(tick - 1, -1), count)
        done_at = failing + 1 if failing is not None else count
        done = cancelled or current >= done_at
        if current >= 0 and "running_at" not in state:
            state["running_at"] = now()
        if done and "completed_at" not in state:
            state["completed_at"] = now()

        timings = state.get("step_seconds")
        began = None
        if 0 <= current < count and not done:
            if state.get("step_began", [None])[0] != current:
                # A run first looked at late (a seeded one) has been through the earlier steps'
                # times; one that is followed as it goes reaches this step about now
                earlier = sum(_step_time(timings, i) for i in range(current))
                state["step_began"] = [current, min(now(), state["running_at"] + earlier)]
            began = _when(state["step_began"][1])
        steps = []
        for index, name in enumerate(names):
            seconds = _step_time(timings, index)
            if cancelled:
                if index < current:
                    steps.append(Step(name, "completed", "success", seconds))
                elif index == current:
                    steps.append(Step(name, "completed", "cancelled", None))
                else:
                    steps.append(Step(name, "completed", "skipped", None))
            elif failing is not None and index == failing and current > failing:
                steps.append(Step(name, "completed", "failure", seconds))
            elif failing is not None and index > failing and current > failing:
                steps.append(Step(name, "completed", "skipped", None))
            elif index < current:
                steps.append(Step(name, "completed", "success", seconds))
            elif index == current:
                steps.append(Step(name, "in_progress", None, None, began))
            else:
                steps.append(Step(name, "queued", None, None))

        if cancelled:
            conclusion, run_state = "cancelled", "completed"
        elif done:
            conclusion = "failure" if failing is not None else "success"
            if outcome == "timed-out":
                conclusion = "timed_out"
            run_state = "completed"
        elif current >= 0:
            conclusion, run_state = None, "in_progress"
        else:
            conclusion, run_state = None, "queued"
        return _status(
            state=run_state,
            conclusion=conclusion,
            steps=tuple(steps),
            started_at=_when(state.get("running_at")),
            completed_at=_when(state.get("completed_at")),
        )

    def cancel(self, run: Run) -> None:
        if run.driver_state.get("cancelled"):
            return
        run.driver_state["cancelled_tick"] = self._tick(run)
        run.driver_state["cancelled"] = True

    def artifacts(self, run: Run) -> ArtifactSource:
        adapter = str(run.strategy_snapshot.get("result", ""))
        base = Path(settings.FAKE_ARTIFACTS_ROOT)
        if _ADAPTER_KEY.fullmatch(adapter):
            return DirectoryArtifactSource(base / adapter / self._outcome(run))
        return DirectoryArtifactSource(base / "_none")  # a folder that is not there: empty


register_driver(FakeDriver())
