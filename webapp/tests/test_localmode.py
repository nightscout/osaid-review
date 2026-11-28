import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from osaid_review.localmode import (
    LIVE_READ,
    LIVE_RUNS,
    OFFLINE,
    REAL_SIGN_IN,
    SQLITE_ENGINE,
    assert_local_safe,
    data_dir_for,
    mode_from_env,
)

ROOT = Path(__file__).resolve().parent.parent
SQLITE = {"default": {"ENGINE": SQLITE_ENGINE, "NAME": "x.sqlite3"}}
POSTGRES = {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}}


@pytest.mark.parametrize("hosts", [["localhost", "127.0.0.1"], ["[::1]"], []])
def test_local_defaults_are_accepted(hosts):
    assert_local_safe(True, SQLITE, hosts)


def test_refuses_without_debug():
    with pytest.raises(ImproperlyConfigured, match="DEBUG"):
        assert_local_safe(False, SQLITE, ["localhost"])


@pytest.mark.parametrize(
    "databases",
    [POSTGRES, {**SQLITE, "replica": POSTGRES["default"]}, {}],
)
def test_refuses_a_database_that_is_not_sqlite(databases):
    with pytest.raises(ImproperlyConfigured, match="SQLite"):
        assert_local_safe(True, databases, ["localhost"])


@pytest.mark.parametrize("host", ["example.org", "*", ".localhost", "0.0.0.0"])  # noqa: S104
def test_refuses_a_host_that_is_not_local(host):
    with pytest.raises(ImproperlyConfigured, match="localhost only"):
        assert_local_safe(True, SQLITE, ["localhost", host])


def test_mode_comes_from_the_token_and_the_runs_switch():
    assert mode_from_env("", False) == OFFLINE
    assert mode_from_env("", True) == OFFLINE  # real runs need a token
    assert mode_from_env("token", False) == LIVE_READ
    assert mode_from_env("token", True) == LIVE_RUNS
    assert mode_from_env("", False, gh_session=True) == LIVE_READ  # the GitHub CLI's session
    assert mode_from_env("", True, gh_session=True) == LIVE_RUNS


def _load_settings_local(**env: str) -> subprocess.CompletedProcess:
    clean = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "DATABASE_URL",
            "DEBUG",
            "ALLOWED_HOSTS",
            "GITHUB_TOKEN",
            "LOCAL_GITHUB_AUTH",
            "LOCAL_REAL_RUNS",
            "DATA_DIR",
            "STORAGE_ROOT",
        )
    }
    script = (
        "import osaid_review.settings_local as s; "
        "print(s.LOCAL_MODE, s.DEBUG, s.DATABASES['default']['NAME'], s.STORAGE_ROOT)"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env={**clean, "DJANGO_SETTINGS_MODULE": "osaid_review.settings_local", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_settings_local_loads_offline_with_no_configuration():
    result = _load_settings_local()
    assert result.returncode == 0, result.stderr
    mode, debug, db_name, _ = result.stdout.split()
    assert (mode, debug) == ("offline", "True")
    assert db_name.endswith("data/local.sqlite3")


def test_settings_local_reads_the_mode_from_the_environment(tmp_path):
    folder = str(tmp_path)
    assert _load_settings_local(GITHUB_TOKEN="t", DATA_DIR=folder).stdout.startswith("live-read")
    both = _load_settings_local(GITHUB_TOKEN="t", LOCAL_REAL_RUNS="1", DATA_DIR=folder)
    assert both.stdout.startswith("live-runs")
    gh = _load_settings_local(LOCAL_GITHUB_AUTH="gh", DATA_DIR=folder)
    assert gh.stdout.startswith("live-read"), gh.stderr
    gh_runs = _load_settings_local(LOCAL_GITHUB_AUTH="gh", LOCAL_REAL_RUNS="1", DATA_DIR=folder)
    assert gh_runs.stdout.startswith("live-runs")


def test_settings_local_refuses_an_unknown_way_to_read_github(tmp_path):
    result = _load_settings_local(LOCAL_GITHUB_AUTH="keychain", DATA_DIR=str(tmp_path))
    assert result.returncode != 0
    assert "LOCAL_GITHUB_AUTH takes gh" in result.stderr


def test_each_mode_has_its_own_folder_and_offline_keeps_data():
    data = Path("data")
    assert data_dir_for(OFFLINE, data) == data
    folders = {data_dir_for(mode, data) for mode in (OFFLINE, LIVE_READ, LIVE_RUNS, REAL_SIGN_IN)}
    assert len(folders) == 4
    assert data_dir_for(LIVE_READ, data) == data / "live-read"


def test_live_read_keeps_its_database_and_reports_apart_from_the_demo():
    result = _load_settings_local(GITHUB_TOKEN="t")
    assert result.returncode == 0, result.stderr
    _, _, db_name, storage = result.stdout.split()
    assert db_name.endswith("data/live-read/local.sqlite3")
    assert storage.endswith("data/live-read")


def test_a_data_dir_that_is_set_wins_over_the_mode_folder(tmp_path):
    result = _load_settings_local(GITHUB_TOKEN="t", DATA_DIR=str(tmp_path))
    assert result.returncode == 0, result.stderr
    _, _, db_name, storage = result.stdout.split()
    assert (Path(db_name), Path(storage)) == (tmp_path / "local.sqlite3", tmp_path)


@pytest.mark.parametrize(
    "env",
    [
        {"DEBUG": "false"},
        {"DATABASE_URL": "postgres://u:p@db.example.org/x"},
        {"ALLOWED_HOSTS": "review.example.org"},
    ],
)
def test_settings_local_refuses_to_load_outside_a_local_setup(env):
    result = _load_settings_local(**env)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr


def test_deployed_settings_have_no_local_mode(settings):
    assert settings.LOCAL_MODE is None
    assert "accounts.local.LocalAutoLoginMiddleware" not in settings.MIDDLEWARE
