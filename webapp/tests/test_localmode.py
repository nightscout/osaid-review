import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from osaid_review.localmode import (
    LIVE_READ,
    OFFLINE,
    REAL_SIGN_IN,
    SQLITE_ENGINE,
    assert_local_safe,
    data_dir_for,
    lan_hosts,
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


def test_lan_hosts_are_exact_names_only():
    assert lan_hosts("") == frozenset()
    assert lan_hosts(" 192.168.4.20, my-mac.local ,") == {"192.168.4.20", "my-mac.local"}
    for loose in ("*", ".local", "0.0.0.0", "my-mac.local,*.lan"):  # noqa: S104
        with pytest.raises(ImproperlyConfigured, match="exact names"):
            lan_hosts(loose)


def test_a_host_opened_to_the_network_is_accepted_only_when_named():
    lan = frozenset({"192.168.4.20"})
    assert_local_safe(True, SQLITE, ["localhost", "192.168.4.20"], lan)
    with pytest.raises(ImproperlyConfigured, match="localhost only"):
        assert_local_safe(True, SQLITE, ["localhost", "192.168.4.21"], lan)
    with pytest.raises(ImproperlyConfigured, match="localhost only"):
        assert_local_safe(True, SQLITE, ["localhost", "192.168.4.20"])  # not named


def test_mode_comes_from_the_token():
    assert mode_from_env("") == OFFLINE
    assert mode_from_env("token") == LIVE_READ
    assert mode_from_env("", gh_session=True) == LIVE_READ  # the GitHub CLI's session


def _load_settings_local(
    show: str = "s.LOCAL_MODE, s.DEBUG, s.DATABASES['default']['NAME'], s.STORAGE_ROOT",
    **env: str,
) -> subprocess.CompletedProcess:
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
            "DATA_DIR",
            "STORAGE_ROOT",
            "LOCAL_LAN_HOSTS",
        )
    }
    script = f"import osaid_review.settings_local as s; print({show})"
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
    gh = _load_settings_local(LOCAL_GITHUB_AUTH="gh", DATA_DIR=folder)
    assert gh.stdout.startswith("live-read"), gh.stderr
    # the old live-runs switch selects nothing now: live-read starts real runs itself
    old = _load_settings_local(LOCAL_GITHUB_AUTH="gh", LOCAL_REAL_RUNS="1", DATA_DIR=folder)
    assert old.stdout.startswith("live-read"), old.stderr


def test_settings_local_refuses_an_unknown_way_to_read_github(tmp_path):
    result = _load_settings_local(LOCAL_GITHUB_AUTH="keychain", DATA_DIR=str(tmp_path))
    assert result.returncode != 0
    assert "LOCAL_GITHUB_AUTH takes gh" in result.stderr


def test_each_mode_has_its_own_folder_and_offline_keeps_data():
    data = Path("data")
    assert data_dir_for(OFFLINE, data) == data
    folders = {data_dir_for(mode, data) for mode in (OFFLINE, LIVE_READ, REAL_SIGN_IN)}
    assert len(folders) == 3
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


def test_settings_local_opens_only_to_the_hosts_named(tmp_path):
    show = "sorted(s.ALLOWED_HOSTS), sorted(s.LOCAL_LAN_HOSTS)"
    closed = _load_settings_local(show, DATA_DIR=str(tmp_path))
    assert closed.returncode == 0, closed.stderr
    assert closed.stdout.strip() == "['127.0.0.1', 'localhost'] []"
    opened = _load_settings_local(show, DATA_DIR=str(tmp_path), LOCAL_LAN_HOSTS="my-mac.local")
    assert opened.returncode == 0, opened.stderr
    assert opened.stdout.strip() == "['127.0.0.1', 'localhost', 'my-mac.local'] ['my-mac.local']"
    loose = _load_settings_local(show, DATA_DIR=str(tmp_path), LOCAL_LAN_HOSTS="*")
    assert loose.returncode != 0 and "exact names" in loose.stderr


def test_the_script_listens_on_every_interface_only_when_asked():
    script = (ROOT.parent / "run_local_gh.sh").read_text()
    assert 'bind=127.0.0.1\nif [[ -n "${LOCAL_LAN_HOSTS:-}" ]]; then\n  bind=0.0.0.0' in script
    assert 'runserver "$bind:$port"' in script and "WARNING: anyone on the network" in script
    assert subprocess.run(["bash", "-n", str(ROOT.parent / "run_local_gh.sh")]).returncode == 0


def test_deployed_settings_have_no_local_mode(settings):
    assert settings.LOCAL_MODE is None
    assert "accounts.local.LocalAutoLoginMiddleware" not in settings.MIDDLEWARE
