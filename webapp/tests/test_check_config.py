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
    assert "trio: Trio, root nightscout/Trio, 1 strategy (simulator), 1 access rule" in out
    assert "loop: Loop" in out
    assert "nocturne: Nocturne" in out
    assert "OK: 3 projects, 2 connections" in out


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
    assert "OK: 3 projects" in good.stdout
