"""Trio's and Loop's forms agree with their harness, jwoglom/trio-test-harness, on its inputs.

A field left at its default is not sent, so its default must be the harness's, and GitHub refuses a
value or an input a workflow does not declare. The harness lives in its own repository: the values
here are its harness/models.py and workflow inputs as of its pull request 42 (30 December 2026).
"""

import re
from itertools import pairwise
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
TANDEMKIT = "jwoglom/TandemKit"
SENSORS = ("libre3", "g7")  # the emulated ones

# What each workflow declares, of the inputs the forms can fill (its app's pull request is `trio` in
# Trio's and `loop` in Loop's). The harness also has inputs no form offers: cherry_pick, xcode, ...
EVERY_WORKFLOW = {"submodules", "devices", "claude_model", "claude_effort"}
EVERY_WORKFLOW |= {"agent_instructions", "agent_minutes"}
DECLARED = {
    "trio": {
        "simulator": EVERY_WORKFLOW | {"trio", "nightscout", "cgm"},
        "faketandem": EVERY_WORKFLOW | {"trio", "nightscout", "cgm", "pump_setup", "pump_scenario"},
        "pod-dash": EVERY_WORKFLOW | {"trio", "nightscout", "pump_setup"},
        "pod-o5": EVERY_WORKFLOW | {"trio", "nightscout", "pump_setup"},
    },
    "loop": {
        "simulator": EVERY_WORKFLOW | {"loop"},
        "faketandem": EVERY_WORKFLOW | {"loop", "pump_setup", "pump_scenario"},
        "pod-dash": EVERY_WORKFLOW | {"loop", "pump_setup"},
        "pod-o5": EVERY_WORKFLOW | {"loop", "pump_setup"},
    },
}
# Every field of the form away from its default, as a request may send them whatever the page shows
EVERYTHING = {
    **CHOSEN,
    "agent_instructions": "Look.",
    "pump_setup": "walk",
    "pump_scenario": "recent-doses",
    "cgm": "libre3",
    "nightscout": "true",
    "devices": "phone+watch",
    "agent_minutes": "45",
}

pytestmark = pytest.mark.django_db


def _strategy(project):
    return load_path(SHIPPED_CONFIG).project(project).strategy("simulator")


def _form(project, repo=None, **values):
    data = {f"f_{name}": value for name, value in values.items()}
    role = "other" if repo else "root"
    form = StrategyForm(_strategy(project), repo or ROOTS[project], role, data=data)
    assert form.is_valid(), form.errors
    return form


def _inputs(project, repo=None, **values):
    return _form(project, repo, **values).inputs()


def _sent(project, inputs):
    """{runner: the inputs it sends}, for each of the strategy's three runners."""
    strategy = _strategy(project)
    _, actions, _ = plan(strategy.runner("actions").options, inputs, {"pump": "simulator"})
    args = local_process.arguments(strategy.runner("local").options, inputs, Path("out"))
    local = dict(a.split("=", 1) for flag, a in pairwise(args) if flag == "-f")
    text = command.script(strategy.runner("command").options, inputs)
    copied = dict(re.findall(r"-f '?([a-z_]+)=([^\s']*)", text))
    return {"actions": actions, "local": local, "command": copied}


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


@pytest.mark.parametrize("pump", PUMPS)
@pytest.mark.parametrize("project", ROOTS)
def test_each_workflow_is_sent_only_what_it_declares(project, pump):
    inputs = {
        **_inputs(project, pump=pump, **EVERYTHING),
        **{"app": project, "trio": "dev", "submodules": "LoopKit/LoopKit#12"},
    }
    # all of it, and nothing else: no field the workflow takes is lost on the way either
    assert set(_sent(project, inputs)["actions"]) == DECLARED[project][pump]


def test_the_cgm_and_the_nightscout_default_to_the_harnesss():
    cgm, nightscout = (_strategy("trio").field(n) for n in ("cgm", "nightscout"))
    assert cgm.default == "simulator" and [c.value for c in cgm.choices] == ["simulator", *SENSORS]
    assert (nightscout.type, nightscout.default) == ("bool", False)
    for pump in PUMPS:
        assert not {"cgm", "nightscout"} & set(_inputs("trio", pump=pump, cgm="simulator"))


@pytest.mark.parametrize("sensor", SENSORS)
@pytest.mark.parametrize("pump", PUMPS)
def test_every_runner_sends_the_nightscout_with_any_pump_and_a_sensor_with_no_pod(pump, sensor):
    form = _form("trio", pump=pump, cgm=sensor, nightscout="true")
    takes_cgm = pump in ("simulator", "faketandem")
    assert ("cgm" in form.values()) is takes_cgm
    assert ("CGM" in {option["label"] for option in form.options()}) is takes_cgm
    for runner, sent in _sent("trio", form.inputs()).items():
        assert sent["nightscout"] == "true", runner
        assert sent.get("cgm") == (sensor if takes_cgm else None), runner


@pytest.mark.parametrize("sensor", SENSORS)
def test_tandemkits_pull_requests_can_have_an_emulated_sensor(sensor):
    # the pump is not asked there: its only choice decides whether the CGM is
    assert _inputs("trio", TANDEMKIT, cgm=sensor) == {"pump": "faketandem", "cgm": sensor}


@pytest.mark.parametrize("sensor", SENSORS)
def test_loop_has_neither_an_emulated_sensor_nor_the_nightscout(sensor):
    strategy = _strategy("loop")
    assert not {"cgm", "nightscout"} & strategy.input_names()
    for pump in PUMPS:
        inputs = _inputs("loop", pump=pump, cgm=sensor, nightscout="true")
        for sent in _sent("loop", inputs).values():
            assert not {"cgm", "nightscout"} & set(sent)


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
