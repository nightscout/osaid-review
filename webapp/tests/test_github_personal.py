"""The personal token: GITHUB_TOKEN, or the GitHub CLI's session (LOCAL_GITHUB_AUTH=gh)."""

import subprocess

import pytest
import responses
from django.core.exceptions import ImproperlyConfigured

from github import GitHubUnavailable, personal
from github.connections import connection_token
from github.live import LiveGateway

API = "https://api.github.com"
CLI_TOKEN = "gho_FROMTHECLI1234567890"
NEWER_TOKEN = "gho_AFTERSIGNINGIN0987654"


class FakeGh:
    """Stands in for `gh`: answers `gh auth token` from a list, one answer per call."""

    def __init__(self, monkeypatch, *answers):
        self.answers = list(answers)
        self.calls = []
        monkeypatch.setattr(personal.shutil, "which", lambda name: f"/opt/bin/{name}")
        monkeypatch.setattr(personal.subprocess, "run", self.run)

    def run(self, command, **kwargs):
        self.calls.append(command)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        code, out = answer
        return subprocess.CompletedProcess(command, code, stdout=out, stderr="")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def fresh():
    personal.forget()
    yield
    personal.forget()


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(personal.time, "monotonic", clock)
    return clock


@pytest.fixture
def gh_mode(settings):
    settings.LOCAL_MODE = "live-read"
    settings.LOCAL_GITHUB_AUTH = "gh"
    settings.GITHUB_TOKEN = ""


def test_without_the_cli_it_is_github_token_and_the_cli_is_never_asked(settings, monkeypatch):
    settings.GITHUB_TOKEN = "ghp_fromtheenvironment"
    gh = FakeGh(monkeypatch)
    assert personal.personal_token() == "ghp_fromtheenvironment"
    settings.GITHUB_TOKEN = ""
    assert personal.personal_token() == ""
    assert gh.calls == []


def test_the_cli_is_asked_for_github_com_and_its_answer_kept_for_a_minute(
    gh_mode, monkeypatch, clock
):
    gh = FakeGh(monkeypatch, (0, CLI_TOKEN + "\n"), (0, NEWER_TOKEN + "\n"))
    assert personal.personal_token() == CLI_TOKEN
    clock.now += personal.GH_KEEP - 1
    assert personal.personal_token() == CLI_TOKEN
    assert gh.calls == [["/opt/bin/gh", "auth", "token", "--hostname", "github.com"]]
    clock.now += 1  # a gh auth switch in the meantime is picked up
    assert personal.personal_token() == NEWER_TOKEN
    assert len(gh.calls) == 2


def test_the_cli_wins_over_github_token_when_asked_for(gh_mode, settings, monkeypatch):
    settings.GITHUB_TOKEN = "ghp_fromtheenvironment"
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    assert personal.personal_token() == CLI_TOKEN


@pytest.mark.parametrize(
    "answer",
    [
        (1, "ghp_SOMETHINGTHATMUSTNOTLEAK\n"),  # signed out, whatever it printed
        (0, ""),
        (0, "two words\n"),
    ],
)
def test_a_cli_that_gives_no_token_says_to_sign_in_and_repeats_none_of_its_output(
    gh_mode, monkeypatch, answer
):
    FakeGh(monkeypatch, answer)
    with pytest.raises(personal.GhSessionUnavailable, match="gh auth login") as caught:
        personal.personal_token()
    assert "MUSTNOTLEAK" not in str(caught.value)
    assert "two words" not in str(caught.value)
    # both kinds of caller handle it
    assert isinstance(caught.value, GitHubUnavailable)
    assert isinstance(caught.value, ImproperlyConfigured)


def test_a_missing_or_hung_cli_is_reported(gh_mode, monkeypatch):
    monkeypatch.setattr(personal.shutil, "which", lambda name: None)
    with pytest.raises(personal.GhSessionUnavailable, match="not installed"):
        personal.personal_token()
    FakeGh(monkeypatch, subprocess.TimeoutExpired("gh", personal.GH_TIMEOUT))
    with pytest.raises(personal.GhSessionUnavailable, match="did not answer"):
        personal.personal_token()


def test_renew_asks_the_cli_again_only_for_its_own_token(gh_mode, monkeypatch):
    gh = FakeGh(monkeypatch, (0, CLI_TOKEN), (0, NEWER_TOKEN), (0, NEWER_TOKEN))
    assert personal.personal_token() == CLI_TOKEN
    assert personal.renew("ghs_somebodyelses") is None
    assert len(gh.calls) == 1
    assert personal.renew(CLI_TOKEN) == NEWER_TOKEN
    assert personal.personal_token() == NEWER_TOKEN  # kept
    assert personal.renew(NEWER_TOKEN) is None  # the CLI still gives the refused one
    assert len(gh.calls) == 3


def test_renew_does_nothing_without_the_cli(settings, monkeypatch):
    settings.GITHUB_TOKEN = "ghp_fromtheenvironment"
    gh = FakeGh(monkeypatch)
    assert personal.renew("ghp_fromtheenvironment") is None
    assert gh.calls == []


@responses.activate
def test_live_read_sends_the_clis_token(gh_mode, monkeypatch):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    responses.get(f"{API}/repos/nightscout/Trio/pulls", json=[])
    LiveGateway().list_open_pulls("nightscout/Trio", None)
    assert responses.calls[0].request.headers["Authorization"] == f"Bearer {CLI_TOKEN}"


@responses.activate
def test_a_401_for_the_clis_token_is_tried_once_more_with_the_clis_new_one(gh_mode, monkeypatch):
    gh = FakeGh(monkeypatch, (0, CLI_TOKEN), (0, NEWER_TOKEN))
    pulls = f"{API}/repos/nightscout/Trio/pulls"
    responses.get(pulls, json={"message": "Bad credentials"}, status=401)
    responses.get(pulls, json=[])
    LiveGateway().list_open_pulls("nightscout/Trio", None)
    sent = [call.request.headers["Authorization"] for call in responses.calls]
    assert sent == [f"Bearer {CLI_TOKEN}", f"Bearer {NEWER_TOKEN}"]
    assert len(gh.calls) == 2


@responses.activate
def test_a_second_401_is_the_answer(gh_mode, monkeypatch):
    FakeGh(monkeypatch, (0, CLI_TOKEN), (0, NEWER_TOKEN))
    pulls = f"{API}/repos/nightscout/Trio/pulls"
    for _ in range(3):
        responses.get(pulls, json={"message": "Bad credentials"}, status=401)
    with pytest.raises(GitHubUnavailable, match="401"):
        LiveGateway().list_open_pulls("nightscout/Trio", None)
    assert len(responses.calls) == 2


@responses.activate
def test_a_signed_out_cli_shows_as_github_unreachable_and_nothing_is_sent(gh_mode, monkeypatch):
    FakeGh(monkeypatch, (1, ""))
    with pytest.raises(GitHubUnavailable, match="gh auth login"):
        LiveGateway().list_open_pulls("nightscout/Trio", None)
    assert len(responses.calls) == 0


def test_live_runs_starts_runs_with_the_clis_token(gh_mode, settings, monkeypatch):
    settings.LOCAL_MODE = "live-runs"
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    assert connection_token("trio") == CLI_TOKEN


def test_live_runs_without_any_token_names_both_ways_to_give_one(settings):
    settings.LOCAL_MODE = "live-runs"
    settings.GITHUB_TOKEN = ""
    with pytest.raises(ImproperlyConfigured, match=r"run_local_gh\.sh.*GITHUB_TOKEN"):
        connection_token("trio")
