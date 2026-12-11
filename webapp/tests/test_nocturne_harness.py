"""Nocturne's browser test form agrees with its harness (nightscout/nocturne-test-harness).

osaid-review sends a field only when its value differs from the field's default, and GitHub refuses
an input a workflow does not declare. So every input the strategy can send must be declared by the
workflow, with the same choices, and every field's default must be the workflow's default: otherwise
a run left at a default would quietly run with another value. The harness lives in its own
repository, so this checks against a summary of what it declares
(fixtures/nocturne-browser-test.toml), and the summary against the workflow itself where a checkout
of the harness is found. The harness's own tests check that its workflow and its parser agree.
"""

import os
import tomllib
from pathlib import Path

import pytest

from registry import get_registry, templates

ROOT = Path(__file__).resolve().parents[2]
with (Path(__file__).parent / "fixtures" / "nocturne-browser-test.toml").open("rb") as _f:
    HARNESS = tomllib.load(_f)
# a field's type, and the type the workflow declares for its input
TYPES = {"choice": {"choice", "number", "string"}, "text": {"string"}}


def _strategy():
    return get_registry().project("nocturne").strategy("browser")


def test_every_input_the_strategy_sends_is_declared_with_its_choices_and_default():
    inputs = HARNESS["inputs"]
    strategy = _strategy()
    sent = {f.input for f in strategy.fields} | {
        name for role in strategy.pr_inputs.values() for name in role
    }
    assert sent <= set(inputs), sent - set(inputs)
    for field in strategy.fields:
        declared = inputs[field.input]
        assert declared["type"] in TYPES[field.type], field.input
        if declared["type"] == "choice":
            # the same choices in the same order: the harness's default is its first
            assert [c.value for c in field.choices] == declared["options"], field.input
        assert str(declared.get("default")) == str(field.default), field.input


def test_the_form_offers_only_what_the_harness_accepts():
    fields = {f.input: f for f in _strategy().fields}
    low, high = HARNESS["limits"]["agent_minutes"]
    assert all(low <= int(c.value) <= high for c in fields["agent_minutes"].choices)
    assert fields["agent_instructions"].max_length == HARNESS["limits"]["agent_instructions_max"]


def test_the_runner_finds_the_workflow_its_job_and_its_run_name():
    runner = next(r for r in _strategy().runners if r.key == "actions")
    assert runner.options["repo"] == "nightscout/nocturne-test-harness"
    assert runner.options["workflow"] == HARNESS["workflow"]
    assert runner.options["job"] in HARNESS["jobs"]
    # GitHub names a run from run-name with the inputs it was given; osaid-review, when it has to
    # find a run by name, fills match_run_name with the inputs it sent. They must name it alike.
    pr = "https://github.com/nightscout/nocturne/pull/123"
    github_name = HARNESS["run-name"].replace("${{ inputs.nocturne || 'main' }}", pr)
    assert "${{" not in github_name
    ours = templates.render(runner.options["match_run_name"], {"inputs.nocturne": pr})
    assert ours == github_name


def _harness_checkout() -> Path | None:
    configured = os.environ.get("NOCTURNE_TEST_HARNESS_DIR")
    path = Path(configured) if configured else Path.home() / "repos" / "nocturne-test-harness"
    return path if (path / ".github" / "workflows" / HARNESS["workflow"]).is_file() else None


@pytest.mark.skipif(_harness_checkout() is None, reason="no checkout of nocturne-test-harness here")
def test_the_summary_is_the_harness_workflow():
    yaml = pytest.importorskip("yaml")
    path = _harness_checkout() / ".github" / "workflows" / HARNESS["workflow"]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as True
    inputs = data.get("on", data.get(True))["workflow_dispatch"]["inputs"]
    for spec in inputs.values():
        spec.pop("description", None)
        spec.pop("required", None)
    assert inputs == HARNESS["inputs"]
    assert data["run-name"] == HARNESS["run-name"]
    assert list(data["jobs"]) == HARNESS["jobs"]


def test_the_autofill_facts_describe_every_choice():
    facts = (ROOT / "webapp" / "config" / "autofill" / "nocturne-browser.md").read_text(
        encoding="utf-8"
    )
    for phrase in ("desktop", "phone", "14 days", "90 days", "empty tenant", "dark", "light"):
        assert phrase in facts, phrase
