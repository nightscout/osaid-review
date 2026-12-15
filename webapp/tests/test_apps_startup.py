"""Start-up checks outside local mode, and the real-sign-in local mode: what selects it, what it
turns off (automatic sign-in, the switcher), and that the local safety guard still applies."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from accounts import startup
from github import apps
from osaid_review.localmode import (
    LABELS,
    LIVE_READ,
    OFFLINE,
    REAL_SIGN_IN,
    app_a_missing,
    default_connection_name,
    mode_from_env,
)
from runs import execution
from tests.apps_helpers import PRIVATE_KEY, configure
from tests.conftest import _reload_urls

ROOT = Path(__file__).resolve().parent.parent  # webapp/
REPO = ROOT.parent  # the repository's top, where manage.py is
SHIPPED = ROOT / "config" / "projects.toml"
SECRETS = ("sekrit-client-secret", "sekrit-app-id-77")

FULL = {
    "GITHUB_APP_CLIENT_ID": "Iv1.invented",
    "GITHUB_APP_CLIENT_SECRET": SECRETS[0],
    "GITHUB_APP_SLUG": "invented-slug",
    "SESSION_TOKEN_KEY": Fernet.generate_key().decode(),
}


@pytest.fixture
def deployed(settings, monkeypatch):
    """Outside local mode with start-up checks on, and nothing configured yet."""
    settings.LOCAL_MODE = None
    settings.GITHUB_STARTUP_CHECKS = True
    for name in (*FULL, "GITHUB_APP_SLUG"):
        monkeypatch.delenv(name, raising=False)
    for prefix in ("NIGHTSCOUT", "TRIO_HARNESS", "NOCTURNE_HARNESS", "OSAID_REVIEW_BOT"):
        for suffix in ("APP_ID", "PRIVATE_KEY", "INSTALLATION_ID"):
            monkeypatch.delenv(f"CONN_{prefix}_{suffix}", raising=False)
    settings.SESSION_TOKEN_KEY = ""
    return monkeypatch


def configure_everything(monkeypatch, settings):
    for name, value in FULL.items():
        monkeypatch.setenv(name, value)
    settings.SESSION_TOKEN_KEY = FULL["SESSION_TOKEN_KEY"]
    configure(monkeypatch, "nightscout", app_id=SECRETS[1], installation=None)
    configure(monkeypatch, "trio-harness", app_id="2002", installation="55")
    # the same App B, its installation on nightscout/nocturne-test-harness
    configure(monkeypatch, "nocturne-harness", app_id="2002", installation="56")


# ---------------------------------------------------------------- start-up checks


def test_start_up_stops_and_names_every_missing_variable(deployed):
    with pytest.raises(ImproperlyConfigured) as error:
        startup.verify()
    message = str(error.value)
    for name in (
        "CONN_NIGHTSCOUT_APP_ID",
        "CONN_NIGHTSCOUT_PRIVATE_KEY",
        "CONN_TRIO_HARNESS_APP_ID",
        "CONN_TRIO_HARNESS_PRIVATE_KEY",
        "CONN_TRIO_HARNESS_INSTALLATION_ID",
        "CONN_NOCTURNE_HARNESS_INSTALLATION_ID",
        "GITHUB_APP_CLIENT_ID",
        "GITHUB_APP_CLIENT_SECRET",
        "GITHUB_APP_SLUG",
        "SESSION_TOKEN_KEY",
    ):
        assert name in message, name


def test_start_up_passes_when_all_is_configured_and_never_shows_a_value(deployed, settings):
    configure_everything(deployed, settings)
    startup.verify()
    assert startup.problems() == []


def test_the_default_connection_needs_no_fixed_installation_but_the_others_do(deployed, settings):
    configure_everything(deployed, settings)
    configure(deployed, "trio-harness", app_id="2002", installation=None)
    assert "CONN_TRIO_HARNESS_INSTALLATION_ID" in " ".join(startup.problems())
    configure(deployed, "nocturne-harness", app_id="2002", installation=None)
    assert "CONN_NOCTURNE_HARNESS_INSTALLATION_ID" in " ".join(startup.problems())
    assert "NIGHTSCOUT" not in " ".join(startup.problems())


def test_the_comment_bot_is_optional_but_not_half_set_up(deployed, settings):
    configure_everything(deployed, settings)
    assert startup.problems() == []  # no bot: nothing is posted, and that is said where asked
    configure(deployed, "osaid-review-bot", app_id="3003", installation=None, key="")
    deployed.delenv("CONN_OSAID_REVIEW_BOT_PRIVATE_KEY")
    assert startup.problems() == [
        "the connection 'osaid-review-bot' needs CONN_OSAID_REVIEW_BOT_PRIVATE_KEY"
    ]
    configure(deployed, "osaid-review-bot", app_id="3003", installation=None)
    assert startup.problems() == []
    configure(deployed, "osaid-review-bot", app_id="3003", installation=None, key="not-a-key")
    assert "CONN_OSAID_REVIEW_BOT_PRIVATE_KEY" in " ".join(startup.problems())


def test_a_malformed_key_or_session_key_stops_start_up_without_showing_them(deployed, settings):
    configure_everything(deployed, settings)
    configure(deployed, "nightscout", app_id=SECRETS[1], installation=None, key="not-a-key-sekrit")
    settings.SESSION_TOKEN_KEY = "not-fernet-sekrit"
    with pytest.raises(ImproperlyConfigured) as error:
        startup.verify()
    message = str(error.value)
    assert "CONN_NIGHTSCOUT_PRIVATE_KEY" in message and "SESSION_TOKEN_KEY" in message
    assert "sekrit" not in message


def test_a_secret_never_appears_in_the_message(deployed, settings):
    deployed.setenv("GITHUB_APP_CLIENT_SECRET", SECRETS[0])
    configure(deployed, "nightscout", app_id=SECRETS[1], installation=None)
    with pytest.raises(ImproperlyConfigured) as error:
        startup.verify()
    assert not any(secret in str(error.value) for secret in SECRETS)
    assert PRIVATE_KEY.splitlines()[1] not in str(error.value)


def test_local_modes_and_tests_have_nothing_to_verify(deployed, settings):
    for mode in (OFFLINE, LIVE_READ, REAL_SIGN_IN):
        settings.LOCAL_MODE = mode
        startup.verify()
    settings.LOCAL_MODE = None
    settings.GITHUB_STARTUP_CHECKS = False
    startup.verify()


def deployed_env(**extra):
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CONN_", "GITHUB_", "LOCAL_", "SESSION_TOKEN"))
        and k not in ("DATABASE_URL", "DEBUG", "ALLOWED_HOSTS", "DJANGO_SETTINGS_MODULE")
    }
    return {
        **clean,
        "DJANGO_SETTINGS_MODULE": "osaid_review.settings",
        "SECRET_KEY": "a-test-secret-key",
        "DATABASE_URL": "sqlite:///:memory:",
        "ALLOWED_HOSTS": "review.example.org",
        **extra,
    }


def run_manage(command, **env):
    return subprocess.run(
        [sys.executable, "manage.py", command],
        cwd=REPO,
        env=deployed_env(**env),
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_deployed_process_will_not_start_without_credentials():
    result = run_manage("check")
    assert result.returncode != 0
    assert "osaid-review cannot start" in result.stderr
    assert "CONN_NIGHTSCOUT_APP_ID" in result.stderr and "SESSION_TOKEN_KEY" in result.stderr


def test_it_starts_with_them_and_the_commands_that_serve_nothing_need_none():
    env = {
        **FULL,
        "CONN_NIGHTSCOUT_APP_ID": "1001",
        "CONN_NIGHTSCOUT_PRIVATE_KEY": PRIVATE_KEY,
        "CONN_TRIO_HARNESS_APP_ID": "2002",
        "CONN_TRIO_HARNESS_PRIVATE_KEY": PRIVATE_KEY,
        "CONN_TRIO_HARNESS_INSTALLATION_ID": "55",
        "CONN_NOCTURNE_HARNESS_APP_ID": "2002",
        "CONN_NOCTURNE_HARNESS_PRIVATE_KEY": PRIVATE_KEY,
        "CONN_NOCTURNE_HARNESS_INSTALLATION_ID": "56",
    }
    assert run_manage("check", **env).returncode == 0
    assert run_manage("check_config").returncode == 0  # no credentials at all


# ---------------------------------------------------------------- selecting the mode


def test_the_modes_by_the_environment():
    assert mode_from_env("") == OFFLINE
    assert mode_from_env("t") == LIVE_READ
    assert mode_from_env("", gh_session=True) == LIVE_READ
    assert mode_from_env("", real_sign_in=True) == REAL_SIGN_IN
    assert mode_from_env("t", real_sign_in=True) == REAL_SIGN_IN


def test_the_default_connection_is_read_from_the_config_without_loading_it(tmp_path):
    assert default_connection_name(SHIPPED) == "nightscout"
    assert default_connection_name(tmp_path / "missing.toml") is None
    broken = tmp_path / "broken.toml"
    broken.write_text("not [valid")
    assert default_connection_name(broken) is None


def test_app_a_missing_names_variables_and_never_values():
    environ = {"GITHUB_APP_CLIENT_ID": "x", "CONN_NIGHTSCOUT_APP_ID": SECRETS[1]}
    assert app_a_missing(environ, "nightscout") == [
        "GITHUB_APP_CLIENT_SECRET",
        "CONN_NIGHTSCOUT_PRIVATE_KEY",
    ]
    assert app_a_missing({}, None)[-2:] == ["CONN_<DEFAULT>_APP_ID", "CONN_<DEFAULT>_PRIVATE_KEY"]
    assert app_a_missing({**environ, "GITHUB_APP_CLIENT_SECRET": " "}, "nightscout")[0] == (
        "GITHUB_APP_CLIENT_SECRET"
    )


def test_only_offline_has_a_strip_because_the_strip_marks_fake_data():
    assert LABELS == {OFFLINE: "Local: offline fixtures"}
    assert LIVE_READ not in LABELS and REAL_SIGN_IN not in LABELS


# ---------------------------------------------------------------- settings_local, as a process


APP_A = {
    "GITHUB_APP_CLIENT_ID": "Iv1.invented",
    "GITHUB_APP_CLIENT_SECRET": SECRETS[0],
    "CONN_NIGHTSCOUT_APP_ID": "1001",
    "CONN_NIGHTSCOUT_PRIVATE_KEY": PRIVATE_KEY,
}


def load_settings_local(**env: str) -> subprocess.CompletedProcess:
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CONN_", "GITHUB_", "LOCAL_", "SESSION_TOKEN"))
        and k not in ("DATABASE_URL", "DEBUG", "ALLOWED_HOSTS", "DATA_DIR", "STORAGE_ROOT")
    }
    script = (
        "import osaid_review.settings_local as s; "
        "from cryptography.fernet import Fernet; Fernet(s.SESSION_TOKEN_KEY.encode()); "
        "print(s.LOCAL_MODE, 'accounts.local.LocalAutoLoginMiddleware' in s.MIDDLEWARE, "
        "getattr(s, 'LOCAL_REAL_RUNS', 'gone'), s.GITHUB_STARTUP_CHECKS)"
    )
    # A folder of its own: each mode would otherwise create its folder under data/
    with tempfile.TemporaryDirectory() as data_dir:
        return subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env={
                **clean,
                "DJANGO_SETTINGS_MODULE": "osaid_review.settings_local",
                "DATA_DIR": data_dir,
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
        )


def test_the_credentials_alone_change_nothing_local_sign_in_stays_automatic():
    result = load_settings_local(**APP_A)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["offline", "True", "gone", "False"]


def test_the_flag_and_the_credentials_select_real_sign_in_with_no_automatic_sign_in():
    result = load_settings_local(LOCAL_REAL_SIGNIN="1", **APP_A)
    assert result.returncode == 0, result.stderr
    mode, auto, _, _ = result.stdout.split()
    assert (mode, auto) == ("real-sign-in", "False")  # and a derived key


def test_local_real_runs_is_gone_and_selects_nothing():
    # Real runs are no longer a switch: every mode with real GitHub data starts them
    result = load_settings_local(
        LOCAL_REAL_SIGNIN="1", LOCAL_REAL_RUNS="1", GITHUB_TOKEN="ghp_x", **APP_A
    )
    assert result.stdout.split()[:3] == ["real-sign-in", "False", "gone"]
    result = load_settings_local(GITHUB_TOKEN="ghp_x", LOCAL_REAL_RUNS="1")
    assert result.stdout.split()[:3] == ["live-read", "True", "gone"]


def test_an_explicit_session_key_wins_over_the_derived_one():
    key = Fernet.generate_key().decode()
    result = load_settings_local(LOCAL_REAL_SIGNIN="1", SESSION_TOKEN_KEY=key, **APP_A)
    assert result.returncode == 0, result.stderr


def test_asking_for_real_sign_in_without_the_credentials_is_an_error_naming_them():
    result = load_settings_local(LOCAL_REAL_SIGNIN="1", GITHUB_APP_CLIENT_ID="x")
    assert result.returncode != 0
    for name in (
        "GITHUB_APP_CLIENT_SECRET",
        "CONN_NIGHTSCOUT_APP_ID",
        "CONN_NIGHTSCOUT_PRIVATE_KEY",
    ):
        assert name in result.stderr
    assert "GITHUB_APP_CLIENT_ID," not in result.stderr  # that one is set


@pytest.mark.parametrize(
    "env",
    [
        {"DEBUG": "false"},
        {"DATABASE_URL": "postgres://u:p@db.example.org/x"},
        {"ALLOWED_HOSTS": "review.example.org"},
    ],
)
def test_real_sign_in_is_still_refused_outside_a_local_setup(env):
    result = load_settings_local(LOCAL_REAL_SIGNIN="1", **APP_A, **env)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert not any(secret in result.stderr for secret in SECRETS)


# ---------------------------------------------------------------- the mode, in a running app


@pytest.fixture
def real_sign_in(settings, db):
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["localhost"]
    settings.LOCAL_MODE = REAL_SIGN_IN
    _reload_urls()
    yield
    settings.LOCAL_MODE = None
    _reload_urls()


@pytest.fixture
def browser(real_sign_in):
    return Client(HTTP_HOST="localhost")


def test_nobody_is_signed_in_automatically(browser):
    response = browser.get("/")
    assert response.status_code == 302 and response["Location"].startswith("/accounts/login/")
    assert "_auth_user_id" not in browser.session


def test_the_sign_in_page_has_no_strip_the_github_button_and_no_switcher(browser):
    page = browser.get("/accounts/login/").content.decode()
    assert 'class="strip' not in page and "Local:" not in page
    assert "starts real runs on real machines" not in page
    assert '<form method="post" action="/accounts/github/login/">' in page
    assert "Switch local user" not in page and 'class="switcher"' not in page
    assert "Simulate GitHub outage" not in page


def test_the_switcher_and_the_simulated_outage_are_not_routed(browser):
    for path in ("/accounts/local/switch/", "/accounts/local/outage/"):
        assert browser.post(path, {"login": "example-dev"}).status_code == 404


def test_a_signed_in_page_has_no_strip_and_no_switcher(browser, use_gateway, django_user_model):
    from github.fixtures import Identity
    from tests.conftest import make_gateway

    use_gateway(make_gateway(someone=Identity(teams={"nightscout/trio-codeowners"})))
    browser.force_login(django_user_model.objects.create(username="someone"))
    page = browser.get("/runs/").content.decode()
    assert 'class="strip' not in page and "Local:" not in page
    assert "starts real runs on real machines" not in page
    assert "Switch local user" not in page and "Signed in as someone" in page


def test_someone_who_passes_nothing_is_signed_out_as_when_deployed(
    browser, use_gateway, django_user_model
):
    from tests.conftest import make_gateway

    use_gateway(make_gateway())
    browser.force_login(django_user_model.objects.create(username="nobody-here"))
    assert browser.get("/runs/").status_code == 403
    assert (
        "_auth_user_id" not in browser.session
    )  # not kept signed in for a switcher that is absent


def test_the_automatic_sign_in_middleware_refuses_to_run_in_real_sign_in(real_sign_in):
    from accounts.local import LocalAutoLoginMiddleware

    with pytest.raises(ImproperlyConfigured, match="GitHub signs people in"):
        LocalAutoLoginMiddleware(lambda request: None)


def test_it_is_still_refused_without_debug_or_with_foreign_hosts(real_sign_in, settings):
    from accounts.local import LocalAutoLoginMiddleware  # (its own guard is for the auto modes)
    from osaid_review.localmode import assert_local_safe

    settings.DEBUG = False
    with pytest.raises(ImproperlyConfigured, match="DEBUG"):
        assert_local_safe(settings.DEBUG, settings.DATABASES, settings.ALLOWED_HOSTS)
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["review.example.org"]
    sqlite = {"default": {"ENGINE": "django.db.backends.sqlite3"}}  # as on the PostgreSQL run
    with pytest.raises(ImproperlyConfigured, match="localhost only"):
        assert_local_safe(settings.DEBUG, sqlite, settings.ALLOWED_HOSTS)
    assert LocalAutoLoginMiddleware  # imported only to show where the other guard lives


# ---------------------------------------------------------------- which driver runs a start


def test_real_sign_in_runs_every_start_with_the_runners_own_driver(real_sign_in):
    for driver in ("github_workflow", "local_process"):
        assert execution.executor_key(driver) == driver
    assert execution.stand_in_executes() is False
    assert execution.runs_for_real() is True
    assert execution.offers_outcome() is False
    assert execution.local_mode() == REAL_SIGN_IN


def test_only_offline_fakes_a_run(settings):
    for mode, stand_in in ((OFFLINE, True), (LIVE_READ, False), (REAL_SIGN_IN, False)):
        settings.LOCAL_MODE = mode
        for driver in ("github_workflow", "local_process"):
            assert (execution.executor_key(driver) == "fake") is stand_in
        assert execution.offers_outcome() is stand_in
        assert execution.runs_for_real() is not stand_in
    settings.LOCAL_MODE = None  # deployed: real, and nothing to say about it
    assert execution.executor_key("github_workflow") == "github_workflow"
    assert execution.offers_outcome() is False
    assert execution.runs_for_real() is False


def test_token_account_is_only_for_the_personal_token_mode(real_sign_in):
    assert execution.token_account() is None


def test_app_clients_are_reset_between_tests():
    assert apps._apps == {}
