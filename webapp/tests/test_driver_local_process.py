"""The local_process driver: a test run as a process on this computer. One test runs a real
process (a few lines of shell written to a temporary folder) to hold the contract end to end; the
others stand a recorder in for subprocess.Popen. No test tooling of any project is ever run."""

import json
import os
import signal
import stat
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

import drivers
from drivers import local_process
from registry.loader import load_text
from registry.testing import CONNECTIONS

driver = drivers.get_driver("local_process")

SCRIPT = """#!/bin/sh
# the last argument is the output folder
for last; do :; done
printf '%s' '{"steps": [{"name": "Build", "status": "completed", "conclusion": "success"},
  {"name": "Agent", "status": "completed", "conclusion": "failure"}]}' > "$last/steps.json"
mkdir -p "$last/demo-e2e-20261129120000"
printf '{"status": "failed"}' > "$last/demo-e2e-20261129120000/run.json"
printf '<p>report</p>' > "$last/report.html"
env > "$last/env.txt"
echo "args: $*"
exit 3
"""


@dataclass
class StandIn:
    snapshot: dict
    pk: int = 7
    driver_state: dict = field(default_factory=dict)

    @property
    def strategy_snapshot(self):
        return self.snapshot


def make_run(directory, pk=7, **config) -> StandIn:
    options = {
        "directory": str(directory),
        "command": ["./run.sh", "job"],
        "input_flag": "-f",
        "output_flag": "--output",
        **config,
    }
    return StandIn({"driver_config": options, "result": "trio_harness"}, pk=pk)


@pytest.fixture
def runs_dir(settings, tmp_path):
    settings.LOCAL_RUNS_DIR = tmp_path / "local-runs"
    return settings.LOCAL_RUNS_DIR


@pytest.fixture
def checkout(tmp_path):
    folder = tmp_path / "checkout"
    folder.mkdir()
    script = folder / "run.sh"
    script.write_text(SCRIPT)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return folder


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        return type("Process", (), {"pid": 424242})()


@pytest.fixture
def popen(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(local_process.subprocess, "Popen", recorder)
    return recorder


# ---------------------------------------------------------------- starting


def test_the_command_gets_each_input_as_a_flag_and_the_output_folder(runs_dir, checkout, popen):
    run = make_run(checkout)
    started = driver.start(run, {"trio": "https://x/pr/1", "notes": "a b; rm -rf /"})
    assert started.ok and started.external_id == "local-7" and started.url is None
    ((args, kwargs),) = popen.calls
    output = runs_dir / "7" / "output"
    assert args == [
        "/bin/sh",
        "-c",
        local_process.WRAPPER,
        "osaid-local-run",
        "./run.sh",
        "job",
        "-f",
        "trio=https://x/pr/1",
        "-f",
        "notes=a b; rm -rf /",  # one argument: never read as shell
        "--output",
        str(output),
    ]
    assert kwargs["cwd"] == checkout and kwargs["start_new_session"] is True
    assert output.is_dir() and run.driver_state["pid"] == 424242


def test_it_hands_on_only_a_small_environment(runs_dir, checkout, popen, monkeypatch):
    monkeypatch.setenv("HOME", "/home/example")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_NEVERNEVER")
    monkeypatch.setenv("SECRET_KEY", "not-this")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///nope")
    monkeypatch.setenv("SOMETHING_ELSE", "no")
    monkeypatch.setenv("EXTRA_ONE", "yes")
    driver.start(make_run(checkout, pass_env=["EXTRA_ONE"]), {})
    env = popen.calls[0][1]["env"]
    assert env["HOME"] == "/home/example" and env["EXTRA_ONE"] == "yes"
    assert env["OSAID_EXIT_FILE"] == str(runs_dir / "7" / "exit_code")
    for name in ("GITHUB_TOKEN", "SECRET_KEY", "DATABASE_URL", "SOMETHING_ELSE"):
        assert name not in env


def test_the_directory_can_come_from_an_environment_variable(
    runs_dir, checkout, popen, monkeypatch
):
    monkeypatch.setenv("DEMO_CHECKOUT", str(checkout))
    run = make_run("~/nowhere-at-all", directory_env="DEMO_CHECKOUT")
    assert driver.start(run, {}).ok
    assert popen.calls[0][1]["cwd"] == checkout


def test_a_missing_folder_is_said_plainly_and_nothing_runs(runs_dir, tmp_path, popen):
    started = driver.start(make_run(tmp_path / "not-here"), {})
    assert not started.ok
    assert started.failure == (
        f"This computer is not set up for this test: there is no folder {tmp_path / 'not-here'}."
    )
    assert not popen.calls


def test_a_command_that_cannot_be_started_is_could_not_start(runs_dir, checkout, monkeypatch):
    def refuse(*args, **kwargs):
        raise FileNotFoundError("no sh")

    monkeypatch.setattr(local_process.subprocess, "Popen", refuse)
    started = driver.start(make_run(checkout), {})
    assert started.failure == "The test could not be started on this computer."


# ---------------------------------------------------------------- following


def test_a_real_process_end_to_end(runs_dir, checkout, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_NEVERNEVER")
    run = make_run(checkout, pk=11)
    assert driver.start(run, {"device": "phone"}).ok
    exit_file = runs_dir / "11" / "exit_code"
    for _ in range(100):
        if exit_file.exists() and exit_file.read_text().strip():
            break
        time.sleep(0.05)
    status = driver.sync(run)
    assert (status.state, status.conclusion) == ("completed", "failure")  # it exited 3
    assert [(s.name, s.conclusion) for s in status.steps] == [
        ("Build", "success"),
        ("Agent", "failure"),
    ]
    log = (runs_dir / "11" / "log.txt").read_text()
    assert "args: job -f device=phone --output" in log
    source = driver.artifacts(run)
    assert {"demo-e2e-20261129120000", "report.html", "steps.json"} <= set(source.names())
    assert source.read("report.html", "report.html", 1000) == b"<p>report</p>"
    assert source.read("demo-e2e-20261129120000", "run.json", 1000) == b'{"status": "failed"}'
    env = source.read("env.txt", "env.txt", 100_000).decode()
    assert "GITHUB_TOKEN" not in env and "OSAID_EXIT_FILE=" in env


def test_running_while_the_process_lives_and_failed_when_it_vanished(runs_dir, tmp_path):
    work = runs_dir / "5"
    (work / "output").mkdir(parents=True)
    run = make_run(tmp_path, pk=5)
    run.driver_state.update({"pid": os.getpid(), "started_at": "2026-11-29T12:00:00+00:00"})
    status = driver.sync(run)
    assert status.state == "in_progress" and status.started_at is not None
    run.driver_state["pid"] = 2**22 + 12345  # nothing has this id
    status = driver.sync(run)
    assert (status.state, status.conclusion) == ("completed", "failure")


def test_exit_zero_is_success_and_a_cancelled_run_reads_cancelled(runs_dir, tmp_path):
    work = runs_dir / "6"
    (work / "output").mkdir(parents=True)
    (work / "exit_code").write_text("0\n")
    run = make_run(tmp_path, pk=6)
    assert driver.sync(run).conclusion == "success"
    run.driver_state["cancelled"] = True
    (work / "exit_code").write_text("143\n")
    assert driver.sync(run).conclusion == "cancelled"


def test_steps_that_do_not_fit_are_left_out_or_cut(tmp_path):
    path = tmp_path / "steps.json"
    path.write_text(json.dumps({"steps": [{"name": "x\u0007y", "status": "weird"}, "junk"]}))
    (step,) = local_process.read_steps(path)
    assert (step.name, step.state, step.conclusion) == ("x y", "queued", None)
    path.write_text("not json")
    assert local_process.read_steps(path) is None
    path.write_text(json.dumps({"steps": [{"name": "n" * 500, "status": "completed"}]}))
    (step,) = local_process.read_steps(path)
    assert len(step.name) == 200 and step.conclusion == "failure"
    path.write_text("x" * (local_process.MAX_STEPS_BYTES + 1))
    assert local_process.read_steps(path) is None


def test_cancel_signals_the_process_group(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(local_process.os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    run = make_run(tmp_path)
    run.driver_state["pid"] = 5150
    driver.cancel(run)
    assert sent == [(5150, signal.SIGTERM)] and run.driver_state["cancelled"] is True


# ---------------------------------------------------------------- the config

CONFIG = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ permission = "write" }]
root = "o/demo"
base_branch = "main"
discover = "none"

[projects.demo.strategies.s]
label = "Check"
summary = "Looks at it."
result = "osaid_review_result"

[projects.demo.strategies.s.runners.here]
driver = "local_process"
runs_on = "This computer"
typical_minutes = [1, 2]
max_per_user = 3
directory = "~/somewhere"
command = ["./go"]
"""
)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('command = ["./go"]', 'command = "./go"', "must be a list of arguments"),
        ('directory = "~/somewhere"', 'directory = ""', '"directory" must be'),
        ('command = ["./go"]', 'command = ["./go"]\npass_env = ["GITHUB_TOKEN"]', "never passed"),
        ('command = ["./go"]', 'command = ["./go"]\npass_env = ["SECRET_KEY"]', "never passed"),
    ],
)
def test_the_runner_is_checked_when_the_config_loads(old, new, message):
    from django.core.exceptions import ImproperlyConfigured

    load_text(CONFIG)
    with pytest.raises(ImproperlyConfigured, match=message):
        load_text(CONFIG.replace(old, new))


def test_the_runner_is_this_computer_with_its_own_limits():
    runner = load_text(CONFIG).project("demo").strategy("s").runner("here")
    assert (runner.label, runner.driver) == ("This computer", "local_process")
    assert runner.max_per_user == 3
    assert Path(local_process.directory(runner.options)) == Path("~/somewhere").expanduser()


def test_a_running_step_is_timed_only_from_its_own_start(tmp_path):
    path = tmp_path / "steps.json"
    path.write_text(
        '{"steps": [{"name": "a", "status": "in_progress"},'
        ' {"name": "b", "status": "in_progress", "started_at": "2026-12-29T01:26:17Z"}]}'
    )
    plain, timed = local_process.read_steps(path)
    assert plain.started_at is None
    assert timed.started_at == datetime(2026, 12, 29, 1, 26, 17, tzinfo=UTC)
