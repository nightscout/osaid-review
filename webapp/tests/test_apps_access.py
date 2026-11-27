"""Which token reads a repository, the two access rules read from real GitHub, and the token a
strategy's connection uses: all through the App client, against canned HTTP."""

import logging
from urllib.parse import urlsplit

import pytest
import responses
from django.core.exceptions import ImproperlyConfigured

from accounts import access
from github import CannotCheck, GitHubUnavailable, NotFound, apps
from github.connections import ConnectionUnavailable, connection_token
from github.live import LiveGateway
from osaid_review.localmode import LIVE_READ, LIVE_RUNS, OFFLINE, REAL_SIGN_IN
from registry import get_registry
from tests.apps_helpers import API, START, Clock, configure, token_body

PERSONAL = "ghp_PERSONALPERSONAL"
USER = "ghu_THEUSERSOWNTOKEN"
HOME = f"{API}/app/installations/99/access_tokens"


@pytest.fixture(autouse=True)
def _app(monkeypatch, settings):
    settings.LOCAL_MODE = None
    settings.GITHUB_READ_TOKEN = ""
    settings.ACCESS_PERMISSION_VIA_USER_TOKEN = True
    clock = Clock()
    monkeypatch.setattr(apps, "now", clock)
    configure(monkeypatch, "nightscout", app_id="1001", installation="99")
    return clock


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def gw() -> LiveGateway:
    return LiveGateway()


def install_token(mocked, installation, token):
    mocked.post(
        f"{API}/app/installations/{installation}/access_tokens",
        json=token_body(token, START + 3600),
        status=201,
    )


def lookup(mocked, kind, name, installation=None):
    url = f"{API}/{kind}/{name}/installation"
    if installation is None:
        mocked.get(url, status=404, json={"message": "Not Found"})
    else:
        mocked.get(url, json={"id": installation})


def home_sees(mocked, repo, status=200, private=False):
    mocked.get(
        f"{API}/repos/{repo}",
        status=status,
        json={"private": private} if status == 200 else {"message": "Not Found"},
    )


def authorizations(mocked, suffix):
    return [
        c.request.headers.get("Authorization")
        for c in mocked.calls
        if urlsplit(c.request.url).path.endswith(suffix)
    ]


# ---------------------------------------------------------------- which token reads a repository


def test_the_installation_on_the_repository_reads_it(gw, mocked):
    lookup(mocked, "repos", "nightscout/Trio", 7)
    install_token(mocked, 7, "ghs_repo")
    assert gw.token_for("nightscout/Trio") == "ghs_repo"
    assert len(mocked.calls) == 2  # the lookup, the token: the home installation is not asked


def test_a_public_repository_with_no_installation_is_read_by_the_home_installation(gw, mocked):
    lookup(mocked, "repos", "loopandlearn/LoopKit")
    install_token(mocked, 99, "ghs_home")
    home_sees(mocked, "loopandlearn/LoopKit")
    assert gw.token_for("loopandlearn/LoopKit") == "ghs_home"
    assert authorizations(mocked, "/repos/loopandlearn/LoopKit") == ["Bearer ghs_home"]


def test_the_public_answer_is_cached_with_the_lookup(gw, mocked):
    lookup(mocked, "repos", "loopandlearn/LoopKit")
    install_token(mocked, 99, "ghs_home")
    home_sees(mocked, "loopandlearn/LoopKit")
    gw.token_for("loopandlearn/LoopKit")
    gw.token_for("loopandlearn/LoopKit")
    assert len(mocked.calls) == 3  # lookup, token, probe: once


def test_a_private_repository_with_no_installation_uses_the_read_token_or_is_unreadable(
    gw, mocked, settings
):
    lookup(mocked, "repos", "someone/private")
    install_token(mocked, 99, "ghs_home")
    home_sees(mocked, "someone/private", status=404)  # private, or at least not for us
    assert gw.token_for("someone/private") is None
    with pytest.raises(NotFound):
        gw.get_repo("someone/private")
    with pytest.raises(NotFound):
        gw.list_open_pulls("someone/private", None)
    with pytest.raises(NotFound):
        gw.read_file("someone/private", "README.md", "main")
    with pytest.raises(NotFound):
        gw.get_pull("someone/private", 1)
    assert not [c for c in mocked.calls if "pulls" in c.request.url or "contents" in c.request.url]
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    assert gw.token_for("someone/private") == "github_pat_READONLY"


def test_a_public_repository_the_installation_token_is_refused_falls_back_to_the_read_token(
    gw, mocked, settings
):
    """Verify first, outcome 2: installation tokens cannot read public repositories outside
    their installation."""
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    lookup(mocked, "repos", "loopandlearn/LoopKit")
    install_token(mocked, 99, "ghs_home")
    home_sees(mocked, "loopandlearn/LoopKit", status=403)
    mocked.get(f"{API}/repos/loopandlearn/LoopKit/pulls", json=[])
    assert gw.list_open_pulls("loopandlearn/LoopKit", None).pulls == []
    assert authorizations(mocked, "/pulls") == ["Bearer github_pat_READONLY"]


def test_a_private_repository_the_home_token_does_see_is_not_read_with_it(gw, mocked):
    lookup(mocked, "repos", "someone/private")
    install_token(mocked, 99, "ghs_home")
    home_sees(mocked, "someone/private", private=True)  # cannot happen, but never trust it
    assert gw.token_for("someone/private") is None


def test_without_a_home_installation_there_is_no_probe(gw, mocked, monkeypatch, settings):
    configure(monkeypatch, "nightscout", app_id="1001", installation=None)
    lookup(mocked, "repos", "loopandlearn/LoopKit")
    assert gw.token_for("loopandlearn/LoopKit") is None
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    assert gw.token_for("loopandlearn/LoopKit") == "github_pat_READONLY"
    assert len(mocked.calls) == 1


def test_an_organisation_is_read_only_through_its_installation(gw, mocked, settings):
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    lookup(mocked, "orgs", "nightscout", 99)
    install_token(mocked, 99, "ghs_home")
    assert gw.token_for("nightscout") == "ghs_home"
    lookup(mocked, "orgs", "loopandlearn")
    assert gw.token_for("loopandlearn") is None  # the read token is for public repositories only


def test_asking_for_nothing_asks_nothing(gw, mocked):
    assert gw.token_for("") is None
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("mode", [LIVE_READ, LIVE_RUNS])
def test_the_personal_token_modes_still_use_the_personal_token_for_everything(
    gw, mocked, settings, mode
):
    settings.LOCAL_MODE = mode
    settings.GITHUB_TOKEN = PERSONAL
    assert gw.token_for("anyone/anything") == PERSONAL
    assert gw.token_for("anyorg") == PERSONAL
    assert len(mocked.calls) == 0


def test_github_down_during_a_lookup_is_unavailable_not_unreadable(gw, mocked):
    mocked.get(f"{API}/repos/nightscout/Trio/installation", status=503, json={})
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("nightscout/Trio")


def test_reading_a_repository_goes_out_with_the_installation_token(gw, mocked):
    lookup(mocked, "repos", "nightscout/Trio", 7)
    install_token(mocked, 7, "ghs_repo")
    mocked.get(
        f"{API}/repos/nightscout/Trio",
        json={
            "full_name": "nightscout/Trio",
            "private": True,
            "fork": False,
            "default_branch": "dev",
            "html_url": "https://github.com/nightscout/Trio",
            "owner": {"login": "nightscout"},
        },
    )
    assert gw.get_repo("nightscout/Trio").private is True
    assert authorizations(mocked, "/repos/nightscout/Trio") == ["Bearer ghs_repo"]


# ---------------------------------------------------------------- the team rule


def membership(mocked, org="nightscout", team="trio-codeowners", login="example-dev", **kw):
    mocked.get(f"{API}/orgs/{org}/teams/{team}/memberships/{login}", **kw)


def test_the_team_rule_reads_the_membership_through_the_installation_in_the_org(gw, mocked):
    lookup(mocked, "orgs", "nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, json={"state": "active", "role": "member"})
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is True
    assert authorizations(mocked, "/memberships/example-dev") == ["Bearer ghs_org"]


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, {"state": "pending"}), (404, {"message": "Not Found"})],
)
def test_a_pending_invitation_or_no_membership_is_not_a_member(gw, mocked, status, body):
    lookup(mocked, "orgs", "nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=status, json=body)
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is False


def test_the_team_rule_cannot_be_checked_where_the_app_is_not_installed(gw, mocked):
    lookup(mocked, "orgs", "loopandlearn")
    with pytest.raises(CannotCheck):
        gw.team_membership("loopandlearn", "maintainers", "example-dev")
    assert not [c for c in mocked.calls if "memberships" in c.request.url]


def test_a_team_check_the_app_may_not_make_cannot_be_checked(gw, mocked):
    lookup(mocked, "orgs", "nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=403, json={"message": "Resource not accessible by integration"})
    with pytest.raises(CannotCheck):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")


def test_github_down_during_the_team_check_is_unavailable(gw, mocked):
    lookup(mocked, "orgs", "nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=502, json={})
    with pytest.raises(GitHubUnavailable):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")


def test_the_rule_says_which_organisation_cannot_be_checked(mocked):
    """Through accounts.access, as the person sees it on /strategies/."""
    lookup(mocked, "orgs", "nightscout")
    project = get_registry().projects[0]
    decision = access.decide(project, LiveGateway(), "example-dev", None)
    assert decision.allowed is False and decision.cannot_check is True
    assert (
        "cannot be checked because osaid-review is not installed in nightscout" in decision.reason
    )


# ---------------------------------------------------------------- the permission rule


def collaborator(mocked, repo, login="example-dev", **kw):
    mocked.get(f"{API}/repos/{repo}/collaborators/{login}/permission", **kw)


def test_way_one_asks_the_installation_about_the_person(gw, mocked):
    lookup(mocked, "repos", "LoopKit/LoopWorkspace", 7)
    install_token(mocked, 7, "ghs_repo")
    collaborator(
        mocked, "LoopKit/LoopWorkspace", json={"permission": "write", "role_name": "write"}
    )
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "write"
    assert authorizations(mocked, "/permission") == ["Bearer ghs_repo"]
    assert USER not in str([c.request.headers for c in mocked.calls])  # the person's token unused


def test_way_two_asks_as_the_person_where_the_app_is_not_installed(gw, mocked):
    lookup(mocked, "repos", "LoopKit/LoopWorkspace")
    mocked.get(
        f"{API}/repos/LoopKit/LoopWorkspace",
        json={"permissions": {"admin": False, "maintain": False, "push": True, "pull": True}},
    )
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "write"
    assert authorizations(mocked, "/repos/LoopKit/LoopWorkspace") == [f"Bearer {USER}"]


def test_way_two_with_no_token_of_the_person_is_none(gw, mocked):
    lookup(mocked, "repos", "LoopKit/LoopWorkspace")
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", None) == "none"
    assert len(mocked.calls) == 1


def test_way_two_can_be_switched_off_and_then_the_rule_refuses(gw, mocked, settings):
    """Verify first, outcome 2: a GitHub App's user token reports reduced permissions."""
    settings.ACCESS_PERMISSION_VIA_USER_TOKEN = False
    lookup(mocked, "repos", "LoopKit/LoopWorkspace")
    mocked.get(f"{API}/repos/LoopKit/LoopWorkspace", json={"permissions": {"push": True}})
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "none"
    assert not [c for c in mocked.calls if c.request.url.endswith("/repos/LoopKit/LoopWorkspace")]
    # through the rule evaluator, as the person meets it
    use = get_registry().projects[1]  # Loop: write access to LoopKit/LoopWorkspace
    decision = access.decide(use, gw, "example-dev", USER)
    assert decision.allowed is False


def test_way_one_that_the_app_may_not_ask_falls_back_to_way_two(gw, mocked):
    lookup(mocked, "repos", "LoopKit/LoopWorkspace", 7)
    install_token(mocked, 7, "ghs_repo")
    collaborator(mocked, "LoopKit/LoopWorkspace", status=403, json={"message": "no"})
    mocked.get(f"{API}/repos/LoopKit/LoopWorkspace", json={"permissions": {"admin": True}})
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "admin"


def test_the_permission_rule_is_never_read_for_a_bad_login(gw, mocked):
    assert gw.repo_permission("LoopKit/LoopWorkspace", "../x", USER) == "none"
    assert len(mocked.calls) == 0


# ---------------------------------------------------------------- the connection's token


def connect(monkeypatch, name, app_id, installation):
    configure(monkeypatch, name, app_id=app_id, installation=installation)


def test_each_connection_uses_its_own_app_and_installation(monkeypatch, mocked):
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    install_token(mocked, 99, "ghs_nightscout")
    assert connection_token("trio-harness") == "ghs_harness"
    assert connection_token("nightscout") == "ghs_nightscout"
    urls = [c.request.url for c in mocked.calls]
    assert urls == [f"{API}/app/installations/55/access_tokens", HOME]


def test_a_connection_token_is_cached(monkeypatch, mocked):
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    assert connection_token("trio-harness") == connection_token("trio-harness")
    assert len(mocked.calls) == 1


def test_a_connection_without_its_variables_is_a_configuration_error_naming_them(monkeypatch):
    with pytest.raises(ImproperlyConfigured) as error:
        connection_token("trio-harness")
    assert "CONN_TRIO_HARNESS_APP_ID" in str(error.value)


def test_a_connection_with_no_fixed_installation_cannot_start_runs(monkeypatch):
    connect(monkeypatch, "trio-harness", "2002", None)
    with pytest.raises(ImproperlyConfigured, match="CONN_TRIO_HARNESS_INSTALLATION_ID"):
        connection_token("trio-harness")


def test_github_refusing_a_connection_token_is_both_unavailable_and_unconfigured(
    monkeypatch, mocked, caplog
):
    connect(monkeypatch, "trio-harness", "2002", "55")
    mocked.post(
        f"{API}/app/installations/55/access_tokens", status=500, json={"message": "ghs_BODY"}
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(ConnectionUnavailable) as error:
        connection_token("trio-harness")
    assert isinstance(error.value, GitHubUnavailable)  # the follow and cancel paths catch these
    assert isinstance(error.value, ImproperlyConfigured)  # the start path catches these
    assert "ghs_BODY" not in str(error.value) + caplog.text


@pytest.mark.parametrize("mode", [OFFLINE, LIVE_READ])
def test_the_modes_the_fake_driver_runs_have_no_connection(settings, mode):
    settings.LOCAL_MODE = mode
    with pytest.raises(ImproperlyConfigured):
        connection_token("trio-harness")


def test_live_runs_uses_the_personal_token_and_never_an_app(settings, mocked):
    settings.LOCAL_MODE = LIVE_RUNS
    settings.GITHUB_TOKEN = PERSONAL
    assert connection_token("trio-harness") == PERSONAL
    assert len(mocked.calls) == 0


def test_real_sign_in_without_real_runs_gives_the_apps_token(settings, monkeypatch, mocked):
    settings.LOCAL_MODE = REAL_SIGN_IN
    settings.LOCAL_REAL_RUNS = False
    settings.GITHUB_TOKEN = PERSONAL
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    assert connection_token("trio-harness") == "ghs_harness"


def test_real_sign_in_with_real_runs_uses_the_connections_app_if_it_has_one(
    settings, monkeypatch, mocked
):
    settings.LOCAL_MODE = REAL_SIGN_IN
    settings.LOCAL_REAL_RUNS = True
    settings.GITHUB_TOKEN = PERSONAL
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    assert connection_token("trio-harness") == "ghs_harness"


def test_real_sign_in_with_real_runs_falls_back_to_the_personal_token(settings, mocked):
    settings.LOCAL_MODE = REAL_SIGN_IN
    settings.LOCAL_REAL_RUNS = True
    settings.GITHUB_TOKEN = PERSONAL
    assert connection_token("trio-harness") == PERSONAL  # no CONN_TRIO_HARNESS_* in the environment
    assert len(mocked.calls) == 0
    settings.GITHUB_TOKEN = ""
    with pytest.raises(ImproperlyConfigured):
        connection_token("trio-harness")


def test_asking_for_a_connection_token_logs_nothing_secret(settings, monkeypatch, mocked, caplog):
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    with caplog.at_level(logging.DEBUG):
        connection_token("trio-harness")
    assert "ghs_harness" not in caplog.text


def test_the_workflow_driver_reaches_its_token_only_through_the_snapshots_connection(
    monkeypatch, mocked
):
    """One strategy's connection is never used for another: the driver passes the connection
    name its run's snapshot carries, and nothing else."""
    from drivers.github_workflow import _Config

    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")

    class Run:
        strategy_snapshot = {
            "driver_config": {"repo": "o/r", "workflow": "w.yml", "ref": "main", "job": "j"},
            "connection": "trio-harness",
        }

    assert _Config(Run()).token() == "ghs_harness"
    Run.strategy_snapshot = {**Run.strategy_snapshot, "connection": "nightscout"}
    install_token(mocked, 99, "ghs_nightscout")
    assert _Config(Run()).token() == "ghs_nightscout"
