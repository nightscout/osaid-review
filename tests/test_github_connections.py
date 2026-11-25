"""Which token a strategy's connection uses, by local mode."""

import logging

import pytest
from django.core.exceptions import ImproperlyConfigured

from github.connections import connection_token
from osaid_review.localmode import LIVE_READ, LIVE_RUNS, OFFLINE

TOKEN = "ghp_SECRETSECRETSECRET1234567890"


def test_live_runs_uses_the_developers_own_token_for_any_connection(settings):
    settings.LOCAL_MODE = LIVE_RUNS
    settings.GITHUB_TOKEN = TOKEN
    assert connection_token("main") == TOKEN
    assert connection_token("another-one") == TOKEN


def test_live_runs_without_a_token_is_a_configuration_error(settings):
    settings.LOCAL_MODE = LIVE_RUNS
    settings.GITHUB_TOKEN = ""
    with pytest.raises(ImproperlyConfigured):
        connection_token("main")


@pytest.mark.parametrize("mode", [OFFLINE, LIVE_READ])
def test_the_fake_driver_runs_the_other_local_modes_so_there_is_no_connection(settings, mode):
    settings.LOCAL_MODE = mode
    settings.GITHUB_TOKEN = TOKEN
    with pytest.raises(ImproperlyConfigured) as error:
        connection_token("main")
    assert TOKEN not in str(error.value)


def test_outside_local_mode_the_connection_must_be_configured(settings, monkeypatch):
    settings.LOCAL_MODE = None
    settings.GITHUB_TOKEN = TOKEN  # never a stand-in outside local mode
    for name in ("APP_ID", "PRIVATE_KEY", "INSTALLATION_ID"):
        monkeypatch.delenv(f"CONN_MAIN_{name}", raising=False)
    with pytest.raises(ImproperlyConfigured, match="CONN_MAIN_APP_ID, CONN_MAIN_PRIVATE_KEY"):
        connection_token("main")


def test_asking_logs_nothing(settings, caplog):
    settings.LOCAL_MODE = LIVE_RUNS
    settings.GITHUB_TOKEN = TOKEN
    with caplog.at_level(logging.DEBUG):
        connection_token("main")
    assert TOKEN not in caplog.text
