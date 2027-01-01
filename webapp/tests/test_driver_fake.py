"""The stand-in driver: it moves a run through its states on a timer, with no network."""

from types import SimpleNamespace

import pytest

import drivers
from adapters import get_adapter
from drivers import fake
from drivers.base import Status


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        t = 1_000_000.0

        def advance(self, seconds):
            self.t += seconds

    state = Clock()
    monkeypatch.setattr(fake, "now", lambda: state.t)
    return state


def make_run(outcome=None, project="demo", strategy="s", adapter="trio_harness", pk=7):
    state = {} if outcome is None else {"outcome": outcome}
    return SimpleNamespace(
        pk=pk,
        project_key=project,
        strategy_key=strategy,
        driver_state=state,
        strategy_snapshot={"result": adapter},
    )


DRIVER = drivers.get_driver("fake")


def names(status):
    return [s.name for s in status.steps]


def test_start_records_when_and_returns_a_fake_id_and_no_url(clock):
    run = make_run()
    started = DRIVER.start(run, {})
    assert started.ok and started.external_id == "fake-7" and started.url is None
    assert run.driver_state["started"] == clock.t


def test_could_not_start_is_a_refusal_that_starts_nothing(clock):
    run = make_run("could-not-start")
    started = DRIVER.start(run, {})
    assert not started.ok and started.failure == "GitHub answered 422. Nothing ran."
    assert "started" not in run.driver_state


def test_one_tick_queued_then_each_step_then_completed(clock):
    run = make_run()
    DRIVER.start(run, {})
    count = len(fake.step_names("demo", "s"))
    status = DRIVER.sync(run)
    assert (status.state, status.conclusion) == ("queued", None)
    assert {s.state for s in status.steps} == {"queued"}
    for index in range(count):
        clock.advance(5)
        status = DRIVER.sync(run)
        assert status.state == "in_progress"
        states = [s.state for s in status.steps]
        assert states[:index] == ["completed"] * index
        assert states[index] == "in_progress"
        assert states[index + 1 :] == ["queued"] * (count - index - 1)
    clock.advance(5)
    status = DRIVER.sync(run)
    assert (status.state, status.conclusion) == ("completed", "success")
    assert {(s.state, s.conclusion) for s in status.steps} == {("completed", "success")}


def test_the_step_length_is_a_setting(clock, settings):
    settings.FAKE_DRIVER_STEP_SECONDS = 1
    run = make_run()
    DRIVER.start(run, {})
    clock.advance(1)
    assert DRIVER.sync(run).state == "in_progress"
    settings.FAKE_DRIVER_STEP_SECONDS = 100
    clock.advance(1)
    assert DRIVER.sync(make_run()).state == "queued"


def test_advance_moves_a_run_one_tick_without_waiting(clock):
    run = make_run()
    DRIVER.start(run, {})
    assert DRIVER.sync(run).state == "queued"
    run.driver_state["advance"] += 1
    assert DRIVER.sync(run).state == "in_progress"
    run.driver_state["advance"] += 100
    assert DRIVER.sync(run).state == "completed"


def test_step_names_come_from_the_file_by_project_and_strategy_with_a_default():
    assert fake.step_names("trio", "simulator") == [
        "Validate inputs",
        "Python environment",
        "Build, install, launch, smoke",
        "Agent (Claude Code tests what the PR describes)",
        "Highlights",
        "Upload run",
    ]
    default = fake.step_names("anything", "else")
    assert len(default) >= 3 and "Build" in default


def test_a_failed_run_breaks_at_the_build_step_and_skips_what_follows(clock):
    run = make_run("failed", project="trio", strategy="simulator")
    DRIVER.start(run, {})
    run.driver_state["advance"] = 3  # the third step (build) is running
    status = DRIVER.sync(run)
    assert status.state == "in_progress" and status.steps[2].state == "in_progress"
    run.driver_state["advance"] = 4
    status = DRIVER.sync(run)
    assert (status.state, status.conclusion) == ("completed", "failure")
    assert [s.conclusion for s in status.steps] == [
        "success",
        "success",
        "failure",
        "skipped",
        "skipped",
        "skipped",
    ]


def test_cancel_freezes_the_run_as_cancelled(clock):
    run = make_run()
    DRIVER.start(run, {})
    run.driver_state["advance"] = 2
    DRIVER.cancel(run)
    clock.advance(1000)
    status = DRIVER.sync(run)
    assert (status.state, status.conclusion) == ("completed", "cancelled")
    assert [s.conclusion for s in status.steps][:3] == ["success", "cancelled", "skipped"]
    DRIVER.cancel(run)  # again: nothing changes
    assert DRIVER.sync(run).conclusion == "cancelled"


def test_the_times_are_set_when_the_status_has_them(clock):
    run = make_run()
    DRIVER.start(run, {})
    assert DRIVER.sync(run).state == "queued"
    clock.advance(5)
    status = DRIVER.sync(run)
    if hasattr(Status, "started_at"):
        assert status.started_at is not None and status.completed_at is None
        clock.advance(500)
        assert DRIVER.sync(run).completed_at is not None


@pytest.mark.parametrize("outcome", ["works", "partial", "broken", "inconclusive", "no-verdict"])
def test_artifacts_are_the_canned_files_for_the_adapter_and_outcome(outcome):
    run = make_run(outcome)
    source = DRIVER.artifacts(run)
    assert source.names()
    adapter = get_adapter("trio_harness")
    result = adapter.collect(source, run)
    assert result.verdict == (None if outcome == "no-verdict" else outcome)


def test_a_combination_with_no_canned_files_is_an_empty_source():
    assert DRIVER.artifacts(make_run("failed")).names() == []
    assert DRIVER.artifacts(make_run("works", adapter="not-an-adapter")).names() == []
    assert DRIVER.artifacts(make_run("works", adapter="../etc")).names() == []


def test_an_unknown_outcome_is_the_default():
    run = make_run("nonsense")
    assert DRIVER.start(run, {}).ok
