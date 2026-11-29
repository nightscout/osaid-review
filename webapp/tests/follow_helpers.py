"""Shared pieces of the tests that follow runs and show results (not collected as tests): a driver
and an adapter whose answers the test chooses, and runs saved directly in any state."""

from contextlib import contextmanager
from datetime import timedelta

from django.utils import timezone

import adapters
import drivers
from adapters.base import PROVIDES, Result
from drivers.artifacts import InMemoryArtifactSource
from drivers.base import _DRIVERS, Started, Status
from pulls.models import PullRequest
from pulls.repositories import for_name
from runs.models import TestRun

SHA = "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b"


class ScriptedDriver:
    """A driver that answers what the test says, and remembers what it was asked."""

    key = "scripted"
    label = "Scripted"
    executes = True
    runs_here = False
    capabilities = frozenset({"steps", "cancel"})
    config_keys: dict[str, bool] = {}
    needs_connection = False

    def __init__(self, capabilities=("steps", "cancel")):
        self.capabilities = frozenset(capabilities)
        self.status = Status(state="queued")
        self.error: Exception | None = None
        self.cancel_error: Exception | None = None
        self.calls: list[tuple] = []
        self.source = InMemoryArtifactSource({})
        self.mutate = None

    def validate(self, strategy, runner):
        return None

    def start(self, run, inputs):
        self.calls.append(("start", run.pk, dict(inputs)))
        return Started(external_id=f"scripted-{run.pk}")

    def sync(self, run):
        self.calls.append(("sync", run.pk))
        if self.mutate:
            self.mutate(run)
        if self.error:
            raise self.error
        return self.status

    def cancel(self, run):
        self.calls.append(("cancel", run.pk))
        if self.cancel_error:
            raise self.cancel_error

    def artifacts(self, run):
        self.calls.append(("artifacts", run.pk))
        return self.source

    def count(self, name: str) -> int:
        return sum(1 for call in self.calls if call[0] == name)


class ScriptedAdapter:
    key = "scripted_result"

    def __init__(self, provides=tuple(PROVIDES)):
        self.provides = frozenset(provides)
        self.result = Result()
        self.error: Exception | None = None
        self.calls = 0

    def collect(self, source, run):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


@contextmanager
def scripted(driver_capabilities=("steps", "cancel"), provides=tuple(PROVIDES)):
    driver = ScriptedDriver(driver_capabilities)
    adapter = ScriptedAdapter(provides)
    drivers.register_driver(driver, replace=True)
    adapters.register_adapter(adapter, replace=True)
    try:
        yield driver, adapter
    finally:
        _DRIVERS.pop("scripted", None)
        adapters.base._ADAPTERS.pop("scripted_result", None)


def make_pull(repo="nightscout/Trio", number=9001, **kwargs) -> PullRequest:
    values = {
        "title": "Show override name",
        "author_login": "example-dev",
        "head_ref": "branch",
        "head_sha": SHA,
        "base_ref": "dev",
        "updated_at": timezone.now(),
        "seen_at": timezone.now(),
        **kwargs,
    }
    pull, _ = PullRequest.objects.update_or_create(
        repository=for_name(repo), number=number, defaults=values
    )
    return pull


def snapshot(**kwargs) -> dict:
    return {
        "project_name": "Trio",
        "label": "Simulator test",
        "summary": "",
        "runs_on": "Somewhere",
        "typical_minutes": [30, 90],
        "driver": "scripted",
        "result": "scripted_result",
        "capabilities": ["steps", "cancel"],
        "provides": sorted(PROVIDES),
        "driver_config": {},
        "connection": "",
        **kwargs,
    }


def make_run(user, pull=None, **kwargs) -> TestRun:
    pull = pull or make_pull()
    values = {
        "requested_by": user,
        "requested_login": user.get_username(),
        "project_key": "trio",
        "strategy_key": "simulator",
        "runner_key": "actions",
        "strategy_snapshot": snapshot(),
        "pull": pull,
        "repo": pull.repo,
        "number": pull.number,
        "title": pull.title,
        "head_sha_at_request": pull.head_sha,
        "author_login": pull.author_login,
        "role": "root",
        "driver_used": "scripted",
        "state": "queued",
        **kwargs,
    }
    return TestRun.objects.create(**values)


def synced(run, seconds: float) -> TestRun:
    """Make the run's saved answer `seconds` old."""
    TestRun.objects.filter(pk=run.pk).update(synced_at=timezone.now() - timedelta(seconds=seconds))
    run.refresh_from_db()
    return run
