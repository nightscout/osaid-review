import subprocess
import sys
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

REPO = Path(__file__).resolve().parent.parent.parent  # the repository's top, where manage.py is


def test_the_shipped_config_passes(capsys):
    call_command("check_config")
    out = capsys.readouterr().out
    assert (
        "trio: Trio, root nightscout/Trio, 1 strategy (simulator with autofill), 2 access rules"
        in out
    )
    assert "loop: Loop" in out
    assert (
        "nocturne: Nocturne, root nightscout/nocturne, 1 strategy (browser with autofill), "
        "1 access rule" in out
    )
    assert (
        "rockit: Rockit, root Nascence-Biomed/rockit, 2 strategies (e2e with autofill, "
        "pebbleos with autofill), 1 access rule" in out
    )
    assert (
        "unifiedaid: UnifiedAID, root open-source-aid/guidelines, 1 strategy (rockit-e2e with "
        "autofill), 1 access rule" in out
    )
    assert (
        "simulators: Simulators, root nightscout/ESP-Sim, 0 strategies (none), 3 access rules"
        in out
    )
    assert "OK: 6 projects, 4 connections" in out


def test_a_bad_file_fails_and_lists_every_problem(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text(
        "[connections.a]\n[projects.x]\nname = 'X'\nroot = 'nope'\nbase_branch = 'main'\n"
        "discover = 'none'\naccess = []\nlogo = 1\n"
    )
    with pytest.raises(CommandError) as raised:
        call_command("check_config", str(bad))
    message = str(raised.value)
    assert "bad.toml: projects.x.root: must look like" in message
    assert 'projects.x: unknown key "logo"' in message
    assert "exactly one connection" in message


AUTOFILL_STRATEGY = """
[connections.a]
default = true

[projects.x]
name = "X"
root = "o/x"
base_branch = "main"
discover = "none"
access = [{ permission = "write" }]

[projects.x.strategies.s]
label = "Check"
summary = "Looks at it."
runs_on = "Some machines"
typical_minutes = [1, 2]
max_per_user = 3
driver = "fake"
result = "osaid_review_result"

[projects.x.strategies.s.autofill]
"""


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ("", 'projects.x.strategies.s.autofill: missing "facts"'),
        ('facts = "autofill/none.md"', "there is no file webapp/config/autofill/none.md"),
        ('facts = "../README.md"', "must be a .md file in webapp/config/"),
        ('facts = "/etc/hosts.md"', "must be a .md file in webapp/config/"),
        ('facts = "projects.toml"', "must be a .md file in webapp/config/"),
        ('facts = "autofill/trio-simulator.md"\nmodel = "x"', 'unknown key "model"'),
        ('facts = "autofill/trio-simulator.md"\nrail_button = 1', "must be true or false"),
    ],
)
def test_an_autofill_needs_a_facts_file_inside_the_config_folder(tmp_path, body, problem):
    bad = tmp_path / "bad.toml"
    bad.write_text(AUTOFILL_STRATEGY + body + "\n")
    with pytest.raises(CommandError) as raised:
        call_command("check_config", str(bad))
    assert problem in str(raised.value)


def test_an_autofill_with_its_facts_file_passes(tmp_path, capsys):
    good = tmp_path / "good.toml"
    good.write_text(AUTOFILL_STRATEGY + 'facts = "autofill/trio-simulator.md"\n')
    call_command("check_config", str(good))
    assert "1 strategy (s with autofill)" in capsys.readouterr().out


def test_the_command_line_exits_non_zero_on_a_bad_file(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("[projects.x]\nname = 1\n")
    ran = subprocess.run(
        [sys.executable, str(REPO / "manage.py"), "check_config", str(bad)],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=False,
    )
    assert ran.returncode != 0
    assert "bad.toml: projects.x" in ran.stderr
    good = subprocess.run(
        [sys.executable, str(REPO / "manage.py"), "check_config"],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=False,
    )
    assert good.returncode == 0, good.stderr
    assert "OK: 6 projects" in good.stdout
