"""Trio's and Loop's forms agree with their harness, jwoglom/trio-test-harness, on the agent.

A field left at its default is not sent, so its default must be the harness's, and GitHub refuses a
value or an input a workflow does not declare. The harness lives in its own repository: the values
here are its harness/models.py and workflow inputs as of its pull request 36 (29 December 2026).
"""

from pathlib import Path

import pytest

from drivers import command, local_process
from drivers.github_workflow import plan
from registry import get_registry
from registry.loader import load_path
from runs.forms import StrategyForm
from tests.pulls_helpers import SHIPPED_CONFIG

DEFAULT_MODEL = "claude-sonnet-5-6"
MODELS = {DEFAULT_MODEL, "claude-opus-5-6", "claude-fable-5-2", "claude-haiku-5-5"}
EFFORTS = ["default", "medium", "high", "xhigh"]
PUMPS = ("simulator", "faketandem", "pod-dash", "pod-o5")
ROOTS = {"trio": "nightscout/Trio", "loop": "LoopKit/LoopWorkspace"}
CHOSEN = {"claude_model": "claude-opus-5-6", "claude_effort": "xhigh"}

pytestmark = pytest.mark.django_db


def _strategy(project):
    return load_path(SHIPPED_CONFIG).project(project).strategy("simulator")


def _inputs(project, **values):
    data = {f"f_{name}": value for name, value in values.items()}
    form = StrategyForm(_strategy(project), ROOTS[project], "root", data=data)
    assert form.is_valid(), form.errors
    return form.inputs()


@pytest.mark.parametrize("project", ROOTS)
def test_the_choices_and_defaults_are_the_harnesss(project):
    model, effort = (_strategy(project).field(n) for n in ("claude_model", "claude_effort"))
    assert model.default == DEFAULT_MODEL and {c.value for c in model.choices} == MODELS
    assert effort.default == "default" and [c.value for c in effort.choices] == EFFORTS
    assert effort.label == "Thinking level"


@pytest.mark.parametrize("project", ROOTS)
def test_every_runner_sends_the_model_and_the_thinking_level(project):
    strategy = _strategy(project)
    for pump in PUMPS:
        inputs = _inputs(project, pump=pump, **CHOSEN)
        _, sent, _ = plan(strategy.runner("actions").options, inputs, {"pump": "simulator"})
        assert CHOSEN.items() <= sent.items(), pump
    args = local_process.arguments(strategy.runner("local").options, inputs, Path("out"))
    text = command.script(strategy.runner("command").options, inputs)
    for name, value in CHOSEN.items():
        assert args[args.index(f"{name}={value}") - 1] == "-f"
        assert f"-f {name}={value}" in text


@pytest.mark.parametrize("project", ROOTS)
def test_the_aliases_of_earlier_runs_become_full_ids(project):
    # at the default nothing is sent, so an older harness checkout still takes the run
    assert _inputs(project, claude_model="sonnet") == {}
    assert _inputs(project, claude_model="opus") == {"claude_model": "claude-opus-5-6"}


def test_the_other_harnesses_have_no_thinking_level_and_keep_their_aliases():
    checked = []
    for project in get_registry().projects:
        for strategy in project.strategies:
            if project.key in ROOTS:
                continue
            assert "claude_effort" not in strategy.input_names()
            model = strategy.field("claude_model")
            assert model.default == "sonnet"
            assert [c.value for c in model.choices] == ["sonnet", "opus"]
            checked.append(f"{project.key}/{strategy.key}")
    assert checked == [
        "nocturne/browser",
        "rockit/e2e",
        "rockit/pebbleos",
        "unifiedaid/rockit-e2e",
    ]
