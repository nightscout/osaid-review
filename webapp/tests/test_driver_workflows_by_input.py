"""The github_workflow driver choosing a workflow by an input's value: a test runner with one
workflow per device, each declaring only its own inputs (GitHub refuses an input a workflow does
not declare), and the job of a reusable workflow call. Canned HTTP only: nothing reaches GitHub.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
import responses
from django.core.exceptions import ImproperlyConfigured

import drivers
from drivers import github_workflow
from drivers.github_workflow import plan
from osaid_review.localmode import LIVE_RUNS
from registry.loader import load_text
from registry.testing import CONNECTIONS

API = "https://api.github.com"
TOKEN = "ghp_SECRETSECRETSECRET1234567890"
REPO = "example-org/runner"
BASE = f"{API}/repos/{REPO}"
RUNS = f"{BASE}/actions/runs"
NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)

driver = drivers.get_driver("github_workflow")

CONFIG = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ permission = "write" }]
root = "example-org/demo"
base_branch = "main"
discover = "none"

[projects.demo.strategies.check]
label = "Check"
summary = "Runs a workflow."
result = "osaid_review_result"

[projects.demo.strategies.check.pr_inputs]
root = { target = "{pr.url}" }

[projects.demo.strategies.check.fixed_inputs]
kind = "full"

[[projects.demo.strategies.check.fields]]
input = "device"
label = "Device"
type = "choice"
default = "phone"
choices = [{ value = "phone", label = "Phone" }, { value = "watch", label = "Watch" }]

[[projects.demo.strategies.check.fields]]
input = "size"
label = "Size"
type = "choice"
default = "small"
show_if = { device = "watch" }
choices = [{ value = "small", label = "Small" }, { value = "large", label = "Large" }]

[[projects.demo.strategies.check.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 100

[projects.demo.strategies.check.runners.actions]
driver = "github_workflow"
runs_on = "Somewhere"
typical_minutes = [1, 5]
max_active = 1
max_per_user_per_day = 3
connection = "main"
repo = "example-org/runner"
ref = "main"
job = "e2e"
workflow_input = "device"
inputs = ["target", "notes"]
rename = { target = "app_ref" }

[projects.demo.strategies.check.runners.actions.workflows.phone]
file = "phone.yml"
match_run_name = ["Phone: {inputs.target}", "Phone: {inputs.target} + {inputs.notes}"]

[projects.demo.strategies.check.runners.actions.workflows.watch]
file = "watch.yml"
inputs = ["size"]
match_run_name = "Watch: {inputs.target} ({inputs.size})"
"""
)


@dataclass
class StandIn:
    snapshot: dict
    pk: int = 41
    created_at: datetime = NOW
    project_key: str = "demo"
    strategy_key: str = "check"
    driver_state: dict = field(default_factory=dict)

    @property
    def strategy_snapshot(self):
        return self.snapshot


@pytest.fixture(autouse=True)
def live_runs(settings, monkeypatch):
    settings.LOCAL_MODE = LIVE_RUNS
    settings.GITHUB_TOKEN = TOKEN
    monkeypatch.setattr(github_workflow, "_now", lambda: NOW)


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def runner():
    strategy = load_text(CONFIG).project("demo").strategy("check")
    return strategy.runner("actions")


def run_for(runner) -> StandIn:
    config = {k: runner.options[k] for k in driver.config_keys if k in runner.options}
    return StandIn(
        {
            "driver_config": config,
            "input_defaults": {"device": "phone", "size": "small"},
            "connection": runner.connection,
            "result": "osaid_review_result",
        }
    )


def sent(call) -> dict:
    return json.loads(call.request.body)["inputs"]


# ---------------------------------------------------------------- choosing


def test_the_input_picks_the_workflow_and_only_its_inputs_are_sent(mocked, runner):
    mocked.post(f"{BASE}/actions/workflows/watch.yml/dispatches", json={"workflow_run_id": 5})
    run = run_for(runner)
    inputs = {"target": "https://x/pr/1", "kind": "full", "device": "watch", "size": "large"}
    assert driver.start(run, inputs).ok
    # the chooser and the fixed input are not this workflow's; target goes under its own name
    assert sent(mocked.calls[0]) == {"app_ref": "https://x/pr/1", "size": "large"}
    assert run.driver_state["workflow"] == "watch.yml"
    assert run.driver_state["inputs"] == {"app_ref": "https://x/pr/1", "size": "large"}


def test_an_input_left_at_its_default_chooses_by_the_default(mocked, runner):
    """A field at its default is not sent, so `device` is missing: its default is phone."""
    mocked.post(f"{BASE}/actions/workflows/phone.yml/dispatches", json={"workflow_run_id": 6})
    run = run_for(runner)
    assert driver.start(run, {"target": "https://x/pr/1", "notes": "look"}).ok
    assert sent(mocked.calls[0]) == {"app_ref": "https://x/pr/1", "notes": "look"}
    assert run.driver_state["workflow"] == "phone.yml"


def test_a_value_with_no_workflow_starts_nothing(mocked, runner):
    run = run_for(runner)
    started = driver.start(run, {"target": "t", "device": "tablet"})
    assert not started.ok and "no workflow for the options chosen" in started.failure
    assert not mocked.calls


def test_plan_without_an_inputs_list_sends_everything():
    config = {"workflow": "one.yml"}
    assert plan(config, {"a": "1", "b": "2"}) == ("one.yml", {"a": "1", "b": "2"}, ())
    limited = {"workflow": "one.yml", "inputs": ["a"], "match_run_name": "x {inputs.a}"}
    assert plan(limited, {"a": "1", "b": "2"}) == ("one.yml", {"a": "1"}, ("x {inputs.a}",))


# ---------------------------------------------------------------- following


def test_the_run_is_found_by_any_of_its_names_with_inputs_renamed_back(mocked, runner):
    """GitHub answered 204: the run is matched on one of the workflow's own run names, rendered
    with the strategy's input names (target, renamed app_ref when sent) and the defaults."""
    mocked.post(f"{BASE}/actions/workflows/phone.yml/dispatches", status=204)
    run = run_for(runner)
    assert driver.start(run, {"target": "https://x/pr/2", "notes": "n"}).ok
    created = (NOW + timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        {
            "id": 70,
            "name": "Phone: https://x/pr/3 + n",
            "event": "workflow_dispatch",
            "created_at": created,
        },
        {
            "id": 71,
            "name": "Phone: https://x/pr/2 + n",
            "event": "workflow_dispatch",
            "created_at": created,
        },
    ]
    mocked.get(f"{BASE}/actions/workflows/phone.yml/runs", json={"workflow_runs": rows})
    mocked.get(f"{RUNS}/71", json={"status": "queued"})
    status = driver.sync(run)
    assert status.external_id == "71" and run.driver_state["run_id"] == "71"


def test_the_called_job_of_a_reusable_workflow_gives_the_steps(mocked, runner):
    run = run_for(runner)
    run.driver_state.update({"run_id": "80", "workflow": "phone.yml"})
    mocked.get(f"{RUNS}/80", json={"status": "in_progress"})
    jobs = [
        {"name": "setup", "steps": [{"name": "Other", "status": "completed"}]},
        {"name": "e2e / e2e", "steps": [{"name": "Build", "number": 1, "status": "in_progress"}]},
    ]
    mocked.get(f"{RUNS}/80/jobs", json={"jobs": jobs})
    status = driver.sync(run)
    assert [s.name for s in status.steps] == ["Build"]


def test_a_job_named_exactly_wins_over_a_called_one():
    jobs = [{"name": "caller / e2e"}, {"name": "e2e"}]
    assert github_workflow._job_named(jobs, "e2e") == {"name": "e2e"}
    assert github_workflow._job_named([{"name": "caller / e2e"}], "e2e") == {"name": "caller / e2e"}
    assert github_workflow._job_named([{"name": "e2e-extra"}], "e2e") is None


# ---------------------------------------------------------------- the config


def broken(old: str, new: str) -> str:
    assert old in CONFIG
    return CONFIG.replace(old, new)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            '[projects.demo.strategies.check.runners.actions.workflows.watch]\nfile = "watch.yml"\n'
            'inputs = ["size"]\nmatch_run_name = "Watch: {inputs.target} ({inputs.size})"\n',
            "",
            'no workflow for device = "watch"',
        ),
        (
            'inputs = ["target", "notes"]',
            'inputs = ["target", "colour"]',
            '"colour" is not an input',
        ),
        ('workflow_input = "device"', 'workflow_input = "notes"', "must be a choice field"),
        ('workflow_input = "device"', 'workflow = "x.yml"\nworkflow_input = "device"', "name one"),
        ('file = "phone.yml"', 'file = "../phone.yml"', "is not a workflow file name"),
        ('rename = { target = "app_ref" }', 'rename = { target = "app ref" }', "an input name"),
        ('"Phone: {inputs.target}",', '"Phone: {inputs.nope}",', "nope"),
    ],
)
def test_the_config_is_checked_when_it_loads(old, new, message):
    with pytest.raises(ImproperlyConfigured, match=message):
        load_text(broken(old, new))
