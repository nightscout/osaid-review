"""What a driver is, and the table of the drivers that exist.

A driver starts, follows and cancels a run on some backend. It holds no state between calls:
anything it needs later goes in the run's `driver_state`. Strategies name a driver by key.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

CAPABILITIES = frozenset({"steps", "cancel"})

# The run object is defined with the runs app; drivers are written against its attributes.
Run = Any
Strategy = Any


@dataclass(frozen=True)
class Started:
    """A run that began (an external id and URL) or one that could not (a reason)."""

    external_id: str | None = None
    url: str | None = None
    failure: str | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None


@dataclass(frozen=True)
class Step:
    name: str
    state: str  # queued, in_progress, completed
    conclusion: str | None = None  # success, failure, cancelled, skipped
    seconds: int | None = None


@dataclass(frozen=True)
class Status:
    state: str  # queued, in_progress, completed
    conclusion: str | None = None  # success, failure, cancelled, timed_out
    steps: tuple[Step, ...] | None = None  # None when the driver cannot report steps
    started_at: datetime | None = None  # timezone-aware, when the run began executing
    completed_at: datetime | None = None  # timezone-aware, when it finished
    # Set when the driver learned the run's identity after `start` (a dispatch GitHub answered
    # without one), so the caller can save it on the run.
    external_id: str | None = None
    external_url: str | None = None


class ArtifactTooLarge(Exception):
    """An artifact, or the file asked for inside it, is bigger than the source will read.

    Raised by `ArtifactSource.read` so that "too big to keep" can be told apart from "not there"
    (which is None). A source that cannot tell the two apart may still return None for both.
    """


class ArtifactSource(Protocol):
    """The files a finished run left behind, listed and fetched by name."""

    def names(self) -> list[str]: ...

    def read(self, artifact_name: str, member_name: str, max_bytes: int) -> bytes | None:
        """One file of one artifact: its bytes, or None if it is absent.

        A file longer than `max_bytes`, or an artifact over the source's own limit, raises
        `ArtifactTooLarge` (a source that predates it may return None instead).
        """
        ...


class Driver(Protocol):
    key: str
    capabilities: frozenset[str]  # a subset of CAPABILITIES
    # The strategy keys only this driver understands, each mapped to whether it is required
    config_keys: Mapping[str, bool]
    needs_connection: bool

    def validate(self, strategy: Strategy) -> None:
        """Check the strategy's settings when the config loads. Raise ValueError to refuse."""
        ...

    def start(self, run: Run, inputs: dict[str, str]) -> Started: ...

    def sync(self, run: Run) -> Status: ...

    def cancel(self, run: Run) -> None: ...

    def artifacts(self, run: Run) -> ArtifactSource: ...


_DRIVERS: dict[str, Driver] = {}


def register_driver(driver: Driver, *, replace: bool = False) -> Driver:
    if not driver.key or not set(driver.capabilities) <= CAPABILITIES:
        raise ValueError(f"Driver {driver.key!r} has an empty key or an unknown capability.")
    if driver.key in _DRIVERS and not replace:
        raise ValueError(f"A driver is already registered for {driver.key!r}.")
    _DRIVERS[driver.key] = driver
    return driver


def get_driver(key: str) -> Driver:
    return _DRIVERS[key]


def driver_keys() -> list[str]:
    return sorted(_DRIVERS)
