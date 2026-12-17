"""Reading GitHub with the GitHub CLI's session (./run_local_gh.sh): the signed-in person is the
CLI's account, and GitHub says what they may do."""

import json

import pytest
import responses
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import NoReverseMatch, reverse

import github
from accounts.access import user_token
from github import CompositeGateway, get_gateway, personal
from github.live import LiveGateway
from tests.gh_helpers import Clock, FakeGh

API = "https://api.github.com"
CLI_TOKEN = "gho_FROMTHECLI1234567890"
OTHER_TOKEN = "gho_ANOTHERACCOUNT098765"
ME = "example-gh-user"  # invented
OTHER = "another-gh-user"  # invented


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(personal.time, "monotonic", clock)
    return clock


@pytest.fixture
def gh_mode(settings, local_mode, monkeypatch, clock):
    """Live read with the CLI's session, the URLs routed for it, and a fresh live gateway. No
    `gh` is installed until a test says what it answers (FakeGh): the real one is never asked."""
    monkeypatch.setattr(personal.shutil, "which", lambda name: None)
    settings.LOCAL_GITHUB_AUTH = "gh"
    settings.GITHUB_TOKEN = ""
    monkeypatch.setattr(github, "_live", None)
    personal.forget()
    local_mode("live-read")
    yield
    personal.forget()


def whoami(request):
    """/user, answered by which token asked."""
    token = request.headers["Authorization"].removeprefix("Bearer ")
    login = {CLI_TOKEN: ME, OTHER_TOKEN: OTHER}.get(token)
    if login is None:
        return 401, {}, json.dumps({"message": "Bad credentials"})
    return 200, {}, json.dumps({"login": login, "id": 1})


def github_says(mocked, login=ME):
    """GitHub's answers about `login` for the shipped projects' rules: in Trio's team, read on
    Loop's root (asked as the person, because GitHub will not tell them about a collaborator),
    write on Nocturne's, nothing on Rockit's (a private repository they cannot see), and read on
    UnifiedAID's and Simulators' (public, and they are not a collaborator)."""
    mocked.add_callback(responses.GET, f"{API}/user", callback=whoami)
    mocked.get(
        f"{API}/orgs/nightscout/teams/trio-codeowners/memberships/{login}",
        json={"state": "active", "role": "member"},
    )
    mocked.get(
        f"{API}/repos/LoopKit/LoopWorkspace/collaborators/{login}/permission",
        json={"message": "Must have push access to view collaborator permission."},
        status=403,
    )
    mocked.get(
        f"{API}/repos/LoopKit/LoopWorkspace",
        json={"full_name": "LoopKit/LoopWorkspace", "permissions": {"pull": True}},
    )
    mocked.get(
        f"{API}/repos/nightscout/nocturne/collaborators/{login}/permission",
        json={"permission": "write", "role_name": "write"},
    )
    for path in (f"collaborators/{login}/permission", ""):
        mocked.get(
            f"{API}/repos/Nascence-Biomed/rockit/{path}".rstrip("/"),
            json={"message": "Not Found"},
            status=404,
        )
    mocked.get(
        f"{API}/repos/open-source-aid/guidelines/collaborators/{login}/permission",
        json={"message": "Must have push access to view collaborator permission."},
        status=403,
    )
    mocked.get(
        f"{API}/repos/open-source-aid/guidelines",
        json={"full_name": "open-source-aid/guidelines", "permissions": {"pull": True}},
    )
    for repo in ("nightscout/ESP-Sim", "jwoglom/faketandem", "LoopKit/pod"):
        mocked.get(
            f"{API}/repos/{repo}/collaborators/{login}/permission",
            json={"message": "Must have push access to view collaborator permission."},
            status=403,
        )
        mocked.get(f"{API}/repos/{repo}", json={"full_name": repo, "permissions": {"pull": True}})


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mocked:
        yield mocked


def test_the_browser_is_signed_in_as_the_clis_account(gh_mode, local_client, monkeypatch, mocked):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    github_says(mocked)
    page = local_client.get("/runs/")
    assert page.status_code == 200
    html = page.content.decode()
    assert f'<div class="app-user">\n      <span>{ME}</span>' in html  # the header names them
    # As the deployed tool looks: no strip (the data is real), no footer line, nobody to
    # switch to and no simulated outage
    assert 'class="strip' not in html
    assert "Signed in as" not in html
    assert 'class="switcher"' not in html
    users = get_user_model().objects
    assert users.filter(username=ME).exists()
    assert not users.filter(username="example-dev").exists()  # no invented person
    assert not users.get(username=ME).has_usable_password()


def allowed(login):
    """The projects the person's saved browser answers let them into, in the registry's order."""
    from housekeeping.models import AccessDecision

    row = AccessDecision.objects.get(login=login.lower(), kind="browser")
    return [key for key, d in row.decisions.items() if d["allowed"]]


def test_what_they_may_do_is_read_from_github_with_the_clis_token(
    gh_mode, local_client, monkeypatch, mocked
):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    github_says(mocked)
    local_client.get("/runs/")
    assert allowed(ME) == ["trio", "nocturne"]
    sent = {call.request.url: call.request.headers["Authorization"] for call in mocked.calls}
    assert set(sent.values()) == {f"Bearer {CLI_TOKEN}"}
    assert f"{API}/repos/LoopKit/LoopWorkspace" in sent  # asked as the person


def test_someone_github_lets_in_nowhere_is_refused_and_stays_signed_in(
    gh_mode, local_client, monkeypatch, mocked
):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    mocked.add_callback(responses.GET, f"{API}/user", callback=whoami)
    mocked.get(
        f"{API}/orgs/nightscout/teams/trio-codeowners/memberships/{ME}",
        json={"message": "Not Found"},
        status=404,
    )
    for repo in (
        "nightscout/Trio",
        "LoopKit/LoopWorkspace",
        "nightscout/nocturne",
        "Nascence-Biomed/rockit",
        "open-source-aid/guidelines",
        "nightscout/ESP-Sim",
        "jwoglom/faketandem",
        "LoopKit/pod",
    ):
        mocked.get(f"{API}/repos/{repo}/collaborators/{ME}/permission", status=403, json={})
        mocked.get(f"{API}/repos/{repo}", json={"permissions": {"pull": True}})
    page = local_client.get("/runs/")
    assert page.status_code == 403
    assert "Access denied" in page.content.decode()
    assert allowed(ME) == []


def test_a_gh_auth_switch_signs_the_browser_in_as_the_other_account(
    gh_mode, local_client, monkeypatch, mocked, clock
):
    FakeGh(monkeypatch, (0, CLI_TOKEN), (0, OTHER_TOKEN))
    github_says(mocked, ME)
    github_says(mocked, OTHER)
    local_client.get("/runs/")
    assert allowed(ME)
    clock.now += personal.GH_KEEP  # the CLI is asked again, and now names the other account
    page = local_client.get("/runs/").content.decode()
    assert f"<span>{OTHER}</span>" in page and f"<span>{ME}</span>" not in page
    assert allowed(OTHER)


def test_there_is_no_strip_because_the_data_and_the_runs_are_real(
    gh_mode, local_client, monkeypatch, mocked
):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    github_says(mocked)
    page = local_client.get("/runs/").content.decode()
    assert 'class="strip' not in page and "Local:" not in page
    assert "starts real runs on real machines" not in page
    assert "Signed in as" not in page


def test_a_signed_out_cli_signs_nobody_in_and_says_what_to_check(
    gh_mode, local_client, monkeypatch, mocked
):
    FakeGh(monkeypatch, (1, ""), (1, ""))
    page = local_client.get("/runs/")
    assert page.status_code == 503
    assert "gh auth status" in page.content.decode()
    assert not get_user_model().objects.exists()
    assert len(mocked.calls) == 0


def test_there_is_no_switcher_or_simulated_outage_to_post_to(
    gh_mode, local_client, monkeypatch, mocked
):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    github_says(mocked)
    with pytest.raises(NoReverseMatch):
        reverse("local_switch")
    with pytest.raises(NoReverseMatch):
        reverse("local_outage")
    assert local_client.post("/accounts/local/switch/", {"login": "example-dev"}).status_code in (
        403,  # refused for want of a CSRF token before anything is routed, or
        404,
    )


def test_the_gateway_is_the_live_one_alone_and_the_persons_token_is_the_clis(gh_mode, monkeypatch):
    FakeGh(monkeypatch, (0, CLI_TOKEN))
    assert isinstance(get_gateway(), LiveGateway)
    request = RequestFactory().get("/")
    request.session = {}
    assert user_token(request) == CLI_TOKEN


def test_with_github_token_the_people_stay_invented(settings, local_mode):
    settings.GITHUB_TOKEN = "ghp_fromtheenvironment"
    settings.LOCAL_GITHUB_AUTH = ""
    local_mode("live-read")
    assert isinstance(get_gateway(), CompositeGateway)
    request = RequestFactory().get("/")
    request.session = {}
    assert user_token(request) is None
    reverse("local_switch")  # the switcher is routed
