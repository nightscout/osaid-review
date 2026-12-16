"""Which token reads a repository, the two access rules read from real GitHub, and the token a
strategy's connection uses: all through the App client, against canned HTTP. Where App A is
installed, and whether its home installation reads public repositories, are what housekeeping
saved (seeded here): never asked of GitHub on the way."""

import logging
from urllib.parse import urlsplit

import pytest
import responses
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from accounts import access
from github import CannotCheck, GitHubUnavailable, NotFound, apps
from github.connections import ConnectionUnavailable, connection_token
from github.live import LiveGateway
from housekeeping import state
from housekeeping.models import ALL, SELECTED, Installation
from osaid_review.localmode import LIVE_READ, OFFLINE, REAL_SIGN_IN
from registry import get_registry
from tests.apps_helpers import API, START, Clock, configure, token_body

PERSONAL = "ghp_PERSONALPERSONAL"
USER = "ghu_THEUSERSOWNTOKEN"
HOME = f"{API}/app/installations/99/access_tokens"


@pytest.fixture(autouse=True)
def _app(db, monkeypatch, settings):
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


def installed(account, installation, repos=None):
    """App A installed on an account, as housekeeping saved it: on all its repositories, or on
    `repos` only."""
    Installation.objects.create(
        connection="nightscout",
        installation_id=installation,
        account=account,
        selection=SELECTED if repos is not None else ALL,
        repositories=[r.lower() for r in repos or []],
        seen_at=timezone.now(),
    )


def home_reads_public(reads=True):
    """What housekeeping's probe found about the home installation."""
    state.save_home_reads_public("nightscout", reads)


def authorizations(mocked, suffix):
    return [
        c.request.headers.get("Authorization")
        for c in mocked.calls
        if urlsplit(c.request.url).path.endswith(suffix)
    ]


# ---------------------------------------------------------------- which token reads a repository


def test_the_installation_on_the_repository_reads_it(gw, mocked):
    installed("nightscout", 7)
    install_token(mocked, 7, "ghs_repo")
    assert gw.token_for("nightscout/Trio") == "ghs_repo"
    assert len(mocked.calls) == 1  # the token: where it is installed is saved, never asked


def test_an_installation_on_selected_repositories_reads_only_those(gw, mocked):
    installed("nightscout", 7, repos=["nightscout/Trio"])
    install_token(mocked, 7, "ghs_repo")
    assert gw.token_for("nightscout/trio") == "ghs_repo"  # case does not matter
    assert gw.token_for("nightscout/nocturne") is None  # not selected, and no public read


def test_a_repository_with_no_installation_is_read_by_the_home_installation(gw, mocked):
    home_reads_public()
    install_token(mocked, 99, "ghs_home")
    mocked.get(f"{API}/repos/loopandlearn/LoopKit/pulls", json=[])
    assert gw.token_for("loopandlearn/LoopKit") == "ghs_home"
    assert gw.list_open_pulls("loopandlearn/LoopKit", None).pulls == []
    assert authorizations(mocked, "/pulls") == ["Bearer ghs_home"]
    assert not [c for c in mocked.calls if c.request.url.endswith("/installation")]


def test_a_private_repository_with_no_installation_is_unreadable_because_github_says_so(gw, mocked):
    """The home installation's token reads a repository it is not installed on only if it is
    public: for a private one GitHub answers 404, which is NotFound."""
    home_reads_public()
    install_token(mocked, 99, "ghs_home")
    mocked.get(f"{API}/repos/someone/private/pulls", status=404, json={"message": "Not Found"})
    with pytest.raises(NotFound):
        gw.list_open_pulls("someone/private", None)


def test_until_the_home_installation_is_known_to_read_public_ones_the_read_token_does(
    gw, mocked, settings
):
    """Verify first, outcome 2: installation tokens cannot read public repositories outside
    their installation; or no housekeeping run has found out yet."""
    assert gw.token_for("loopandlearn/LoopKit") is None
    with pytest.raises(NotFound):
        gw.list_open_pulls("loopandlearn/LoopKit", None)
    home_reads_public(False)
    assert gw.token_for("loopandlearn/LoopKit") is None
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    mocked.get(f"{API}/repos/loopandlearn/LoopKit/pulls", json=[])
    assert gw.list_open_pulls("loopandlearn/LoopKit", None).pulls == []
    assert authorizations(mocked, "/pulls") == ["Bearer github_pat_READONLY"]


def test_without_a_home_installation_the_probe_answer_is_not_used(gw, mocked, monkeypatch):
    configure(monkeypatch, "nightscout", app_id="1001", installation=None)
    home_reads_public()
    assert gw.token_for("loopandlearn/LoopKit") is None
    assert len(mocked.calls) == 0


def test_an_organisation_is_read_only_through_its_installation(gw, mocked, settings):
    settings.GITHUB_READ_TOKEN = "github_pat_READONLY"
    home_reads_public()
    installed("nightscout", 99, repos=["nightscout/Trio"])
    install_token(mocked, 99, "ghs_home")
    assert gw.token_for("nightscout") == "ghs_home"
    assert gw.token_for("loopandlearn") is None  # the read token is for public repositories only


def test_asking_for_nothing_asks_nothing(gw, mocked):
    assert gw.token_for("") is None
    assert len(mocked.calls) == 0


def test_the_personal_token_mode_still_uses_the_personal_token_for_everything(gw, mocked, settings):
    settings.LOCAL_MODE = LIVE_READ
    settings.GITHUB_TOKEN = PERSONAL
    assert gw.token_for("anyone/anything") == PERSONAL
    assert gw.token_for("anyorg") == PERSONAL
    assert len(mocked.calls) == 0


def test_github_down_while_getting_the_token_is_unavailable_not_unreadable(gw, mocked):
    installed("nightscout", 7)
    mocked.post(f"{API}/app/installations/7/access_tokens", status=503, json={})
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("nightscout/Trio")


def test_reading_a_repository_goes_out_with_the_installation_token(gw, mocked):
    installed("nightscout", 7)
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
    installed("nightscout", 99, repos=["nightscout/Trio"])
    install_token(mocked, 99, "ghs_org")
    membership(mocked, json={"state": "active", "role": "member"})
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is True
    assert authorizations(mocked, "/memberships/example-dev") == ["Bearer ghs_org"]


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, {"state": "pending"}), (404, {"message": "Not Found"})],
)
def test_a_pending_invitation_or_no_membership_is_not_a_member(gw, mocked, status, body):
    installed("nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=status, json=body)
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is False


def test_the_team_rule_cannot_be_checked_where_the_app_is_not_installed(gw, mocked):
    with pytest.raises(CannotCheck):
        gw.team_membership("loopandlearn", "maintainers", "example-dev")
    assert len(mocked.calls) == 0


def test_a_team_check_the_app_may_not_make_cannot_be_checked(gw, mocked):
    installed("nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=403, json={"message": "Resource not accessible by integration"})
    with pytest.raises(CannotCheck):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")


def test_github_down_during_the_team_check_is_unavailable(gw, mocked):
    installed("nightscout", 99)
    install_token(mocked, 99, "ghs_org")
    membership(mocked, status=502, json={})
    with pytest.raises(GitHubUnavailable):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")


def test_the_rule_says_which_organisation_cannot_be_checked(mocked):
    """Through accounts.access, as the person sees it on /strategies/."""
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
    installed("LoopKit", 7)
    install_token(mocked, 7, "ghs_repo")
    collaborator(
        mocked, "LoopKit/LoopWorkspace", json={"permission": "write", "role_name": "write"}
    )
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "write"
    assert authorizations(mocked, "/permission") == ["Bearer ghs_repo"]
    assert USER not in str([c.request.headers for c in mocked.calls])  # the person's token unused


def test_way_two_asks_as_the_person_where_the_app_is_not_installed(gw, mocked):
    mocked.get(
        f"{API}/repos/LoopKit/LoopWorkspace",
        json={"permissions": {"admin": False, "maintain": False, "push": True, "pull": True}},
    )
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "write"
    assert authorizations(mocked, "/repos/LoopKit/LoopWorkspace") == [f"Bearer {USER}"]


def test_way_two_with_no_token_of_the_person_is_none(gw, mocked):
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", None) == "none"
    assert len(mocked.calls) == 0


def test_way_two_can_be_switched_off_and_then_the_rule_refuses(gw, mocked, settings):
    """Verify first, outcome 2: a GitHub App's user token reports reduced permissions."""
    settings.ACCESS_PERMISSION_VIA_USER_TOKEN = False
    mocked.get(f"{API}/repos/LoopKit/LoopWorkspace", json={"permissions": {"push": True}})
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", USER) == "none"
    assert not [c for c in mocked.calls if c.request.url.endswith("/repos/LoopKit/LoopWorkspace")]
    # through the rule evaluator, as the person meets it
    use = get_registry().projects[1]  # Loop: write access to LoopKit/LoopWorkspace
    decision = access.decide(use, gw, "example-dev", USER)
    assert decision.allowed is False


def test_way_one_that_the_app_may_not_ask_falls_back_to_way_two(gw, mocked):
    installed("LoopKit", 7)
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


def test_offline_where_the_stand_in_runs_everything_has_no_connection(settings):
    settings.LOCAL_MODE = OFFLINE
    with pytest.raises(ImproperlyConfigured):
        connection_token("trio-harness")


def test_live_read_uses_the_personal_token_and_never_an_app(settings, mocked):
    settings.LOCAL_MODE = LIVE_READ
    settings.GITHUB_TOKEN = PERSONAL
    assert connection_token("trio-harness") == PERSONAL
    assert len(mocked.calls) == 0


def test_real_sign_in_uses_the_connections_app_if_it_has_one(settings, monkeypatch, mocked):
    settings.LOCAL_MODE = REAL_SIGN_IN
    settings.GITHUB_TOKEN = PERSONAL
    connect(monkeypatch, "trio-harness", "2002", "55")
    install_token(mocked, 55, "ghs_harness")
    assert connection_token("trio-harness") == "ghs_harness"


def test_real_sign_in_falls_back_to_the_personal_token(settings, mocked):
    settings.LOCAL_MODE = REAL_SIGN_IN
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


# ---------------------------------------------------------------- whether a repository is public


def test_a_repository_the_app_is_not_installed_on_is_public_to_it(gw, mocked):
    from github.gateway import PUBLIC

    assert gw.visibility("loopandlearn/LoopKit") == PUBLIC
    assert not mocked.calls  # nothing is asked of GitHub


def test_an_installed_repository_is_what_its_installation_listed(gw, mocked):
    from github.gateway import PRIVATE, PUBLIC, UNKNOWN

    installed("nightscout", 7)
    state.save_repo_privacy("nightscout", {"nightscout/secret": True, "nightscout/trio": False})
    assert gw.visibility("nightscout/Secret") == PRIVATE
    assert gw.visibility("nightscout/Trio") == PUBLIC
    assert gw.visibility("nightscout/new-since") == UNKNOWN  # not listed at the last run
    assert not mocked.calls


def test_housekeeping_keeps_each_installations_list_of_private_repositories(gw, mocked):
    from housekeeping import run as housekeeping_run

    installed("nightscout", 7)
    install_token(mocked, 7, "ghs_repo")
    mocked.get(
        f"{API}/installation/repositories",
        json={
            "repositories": [
                {"full_name": "nightscout/Trio", "private": False},
                {"full_name": "nightscout/Secret", "private": True},
                {"full_name": "nightscout/Unsaid"},  # privacy not said: counted private
            ]
        },
    )
    assert housekeeping_run.repo_privacy() == "nightscout: 2 private, 1 public"
    assert state.repo_privacy("nightscout", "nightscout/trio") == state.PUBLIC
    assert state.repo_privacy("nightscout", "nightscout/secret") == state.PRIVATE
    assert state.repo_privacy("nightscout", "nightscout/unsaid") == state.PRIVATE
    assert authorizations(mocked, "/installation/repositories") == ["Bearer ghs_repo"]


def test_without_an_answer_from_github_housekeeping_keeps_what_it_had(gw, mocked):
    from housekeeping import run as housekeeping_run

    installed("nightscout", 7)
    state.save_repo_privacy("nightscout", {"nightscout/secret": True})
    install_token(mocked, 7, "ghs_repo")
    mocked.get(f"{API}/installation/repositories", status=502)
    with pytest.raises(GitHubUnavailable):
        housekeeping_run.repo_privacy()
    assert state.repo_privacy("nightscout", "nightscout/secret") == state.PRIVATE
