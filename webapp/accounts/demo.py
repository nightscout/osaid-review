"""Invented runs for the demo data: one in every state and verdict, each held where it is.

`seed_demo` calls `seed_runs`. It lives here, with the command, because it knows the local
stand-in driver by name, which nothing in runs/ may. The runs are described in
fixtures/seed_runs.toml (see its header for the fields). Each is a run of the stand-in driver with
`hold` set, so opening its page does not move it on; its state, steps and times come from the
driver's own `sync`, and its result from the real adapter reading fixtures/artifacts, exactly as
for a run started by hand.

Offline only: the runs are the stand-in's, on invented pull requests, so nothing is seeded where
the GitHub data is real (a real pull request with a demo run's number would otherwise get one).

Idempotent: a run is identified by `driver_state["seeded"]`; one that exists is left alone,
except that a run that is still going has its clock moved up to now, so a demo left standing for
days still shows "queued for 6 minutes" and "running for 22 minutes".
"""

import tomllib
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from drivers import fake
from drivers.artifacts import DirectoryArtifactSource, InMemoryArtifactSource
from pulls.repositories import saved_pull
from registry import get_registry
from runs import results
from runs.execution import STAND_IN_KEY, local_mode, stand_in_executes
from runs.models import ACTIVE_STATES, COMPLETED, QUEUED, START_FAILED, STARTING, TestRun
from runs.start import snapshot as strategy_snapshot
from runs.sync import sync_run

# Invented identifiers: the log link of a demo run points at a repository that does not exist
RUN_ID_BASE = 100_000_000_000
LOG_BASE = "https://github.com/example-org/runner/actions/runs"
# How long ago a demo run that "could not be checked" was last checked
UNCHECKED_FOR = timedelta(minutes=6)

SNAPSHOT_DEFAULTS = {
    "summary": "",
    "runs_on": "",
    "typical_minutes": [1, 2],
    "driver": "",
    "result": "osaid_review_result",
    "capabilities": [],
    "provides": [],
    "driver_config": {},
    "connection": "",
    "max_per_user": 1,
    "limit_hours": 24,
}


def seed_file() -> Path:
    return Path(
        getattr(settings, "SEED_RUNS_FILE", settings.BASE_DIR / "fixtures" / "seed_runs.toml")
    )


def load_specs(path: Path | None = None) -> list[dict]:
    """The runs of the file, each with the shared snapshot it names (`snapshot_from`) filled in."""
    with (path or seed_file()).open("rb") as handle:
        data = tomllib.load(handle)
    shared = data.get("snapshots", {})
    return [
        {**spec, "snapshot": shared[spec["snapshot_from"]]} if "snapshot_from" in spec else spec
        for spec in data.get("runs", [])
    ]


def _snapshot(spec: dict) -> dict:
    """The strategy and runner as the run kept them: the registry's (the spec's `runner`, else the
    strategy's first), or the one the spec carries (a strategy that has since been removed)."""
    if "snapshot" in spec:
        return {**SNAPSHOT_DEFAULTS, **spec["snapshot"]}
    project = get_registry().project(spec["project"])
    strategy = project.strategy(spec["strategy"])
    runner = strategy.runner(spec["runner"]) if "runner" in spec else strategy.runners[0]
    return strategy_snapshot(project, strategy, runner)


def _times(spec: dict, now):
    """(created, running_at, completed_at) of the run, by the spec's minutes."""
    queued = timedelta(minutes=spec.get("queued_minutes", 1))
    if spec["state"] == "running" and "running_minutes" in spec:
        running_at = now - timedelta(minutes=spec["running_minutes"])
        return running_at - queued, running_at, None
    created = now - timedelta(hours=spec.get("hours_ago", 1))
    running_at = created + queued
    if spec["state"] in ("finished", "failed"):
        return created, running_at, running_at + timedelta(minutes=spec.get("took_minutes", 30))
    if spec["state"] == "cancelled":
        return created, running_at, running_at + timedelta(minutes=spec.get("running_minutes", 5))
    return created, running_at, None


def _driver_state(spec: dict, count: int, running_at, completed_at) -> dict:
    state: dict = {
        "hold": True,
        "seeded": spec["key"],
        "outcome": spec.get("outcome", "works"),
        "advance": 0,
    }
    kind = spec["state"]
    if kind in ("running", "cancelled"):
        state["advance"] = int(spec.get("at_step", 0)) + 1
    elif kind in ("finished", "failed"):
        state["advance"] = count + 2
    if kind != "queued" and kind != "starting" and kind != "start_failed":
        state["running_at"] = running_at.timestamp()
    if completed_at is not None:
        state["completed_at"] = completed_at.timestamp()
    if kind == "cancelled":
        state["cancelled"] = True
        state["cancelled_tick"] = state["advance"]
    if spec.get("match_overdue"):
        state["match_overdue"] = True
    if "step_seconds" in spec:
        state["step_seconds"] = list(spec["step_seconds"])
    return state


def _source(spec: dict):
    """What the run's result is read from when it is not the stand-in's own canned files."""
    if spec.get("results") == "missing":
        return InMemoryArtifactSource({})
    if spec.get("results") == "too_large":
        folder = (
            Path(settings.FAKE_ARTIFACTS_ROOT)
            / _snapshot(spec)["result"]
            / spec.get("outcome", "works")
        )
        return DirectoryArtifactSource(folder, max_artifact_bytes=int(spec["artifact_limit_bytes"]))
    return None


def _create(spec: dict, now, position: int) -> TestRun | None:
    repo, _, number = spec["pull"].rpartition("#")
    pull = saved_pull(repo, int(number))
    if pull is None:
        return None
    try:
        snapshot = _snapshot(spec)
    except KeyError:  # another configuration, without that project or strategy
        return None
    user, made = get_user_model().objects.get_or_create(username=spec["user"])
    if made:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    names = fake.step_names(spec["project"], spec["strategy"])
    created, running_at, completed_at = _times(spec, now)
    kind = spec["state"]
    overridden = spec.get("results") in ("missing", "too_large")
    run = TestRun.objects.create(
        requested_by=user,
        requested_login=user.get_username(),
        project_key=spec["project"],
        strategy_key=spec["strategy"],
        runner_key=snapshot.get("runner_key") or spec.get("runner") or "default",
        strategy_snapshot=snapshot,
        pull=pull,
        repo=pull.repo,
        number=pull.number,
        title=pull.title,
        head_sha_at_request=spec.get("request_sha", pull.head_sha),
        head_repo=pull.head_repo,
        is_fork=pull.is_fork,
        author_login=pull.author_login,
        author_association=pull.author_association,
        role="root" if repo.lower() == _root_repo(spec).lower() else "other",
        inputs={},
        options=spec.get("options", []),
        field_values=spec.get("field_values", {}),
        instructions=spec.get("instructions", ""),
        external_id=str(RUN_ID_BASE + position) if kind not in ("starting", "start_failed") else "",
        external_url=(
            f"{LOG_BASE}/{RUN_ID_BASE + position}"
            if kind not in ("starting", "start_failed")
            else ""
        ),
        driver_state=_driver_state(spec, len(names), running_at, completed_at),
        state=STARTING,
        # a result that is shown as it was found is not collected by the sync that follows
        results_state="stored" if overridden else "pending",
        local_mode=local_mode(),
        driver_used=STAND_IN_KEY,
        cancelled_by_login=spec.get("cancelled_by", ""),
    )
    if kind == "start_failed":
        run.state = START_FAILED
        run.failure_reason = spec.get("failure_reason", "")
        run.save()
    elif kind != "starting":
        run.state = QUEUED
        run.save()
        sync_run(run)
        if overridden and run.state == COMPLETED:
            run.results_state = results.PENDING
            run.save(update_fields=["results_state"])
            results.collect(run, source=_source(spec))
    updates = {"created_at": created}
    if spec.get("unreachable"):
        # from here on, asking about it fails, and what is saved was checked a while ago
        run.driver_state["unreachable"] = True
        updates |= {"driver_state": run.driver_state, "synced_at": now - UNCHECKED_FOR}
    if spec.get("comment_posted"):
        updates |= {
            "comment_url": f"{pull.html_url}#issuecomment-{RUN_ID_BASE + position}",
            "comment_login": run.requested_login,
            "comment_at": completed_at,
        }
    if kind == "cancelled":
        updates["cancelled_at"] = completed_at
    TestRun.objects.filter(pk=run.pk).update(**updates)
    return run


def _root_repo(spec: dict) -> str:
    return get_registry().project(spec["project"]).root


def _refresh(run: TestRun, spec: dict, now) -> None:
    """Move the clock of a run that is still going up to now."""
    created, running_at, _ = _times(spec, now)
    if "running_at" in run.driver_state:
        run.driver_state["running_at"] = running_at.timestamp()
    run.driver_state.pop("step_began", None)
    run.save(update_fields=["driver_state"])
    TestRun.objects.filter(pk=run.pk).update(created_at=created)
    if run.driver_state.get("unreachable"):
        TestRun.objects.filter(pk=run.pk).update(synced_at=now - UNCHECKED_FOR)
    elif run.state != STARTING:
        sync_run(run)


def seed_runs(path: Path | None = None, first: int = 0) -> tuple[int, int]:
    """Create the demo runs that do not exist yet. Returns (created, already there). Offline
    only: anywhere else it creates nothing and returns (0, 0)."""
    if not stand_in_executes():
        return 0, 0
    now = timezone.now()
    existing = {
        str(run.driver_state.get("seeded")): run
        for run in TestRun.objects.all()
        if run.driver_state.get("seeded")
    }
    created = 0
    for position, spec in enumerate(load_specs(path)):
        found = existing.get(spec["key"])
        if found is not None:
            if found.state in ACTIVE_STATES:
                _refresh(found, spec, now)
            continue
        if _create(spec, now, first + position) is not None:
            created += 1
    return created, len(existing)
