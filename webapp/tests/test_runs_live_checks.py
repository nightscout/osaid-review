"""What starting and cancelling a run ask GitHub there and then, rather than take from a copy: the
person's access to the one project concerned, and at the start the pull request and its
repository. If GitHub cannot answer, nothing is started or stopped, and the refusal is on record.
The confirm page may restate from what is saved, and says so when GitHub could not be asked."""

from dataclasses import replace
from datetime import timedelta

import pytest
from django.utils import timezone
from django.utils.html import escape

from accounts import access, session_token
from github import GitHubUnavailable, NotFound
from github.fixtures import FixtureGateway, Identity, simulate_outage
from pulls.models import PullRequest, Repository
from runs.flow import CANCEL_SIGN_IN
from runs.models import AuditEvent, TestRun
from runs.views import CANCEL_NO_ACCESS, CANCEL_UNCONFIRMED
from runs.views import UNCONFIRMED as PULL_UNCONFIRMED
from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES
from tests.follow_helpers import make_run, scripted
from tests.pulls_helpers import body
from tests.runs_helpers import DEPLOYED

PR = "/pr/jwoglom/TandemKit/9004/"
TEAM = "nightscout/trio-codeowners"
START = {"project": "demo", "strategy": "s"}

# The run tests' small project, and a second one with a rule of another kind, so that asking
# about "the one project concerned" can be told apart from asking about every project
TWO_PROJECTS = (
    DEPLOYED
    + """
[projects.other]
name = "Other"
access = [{ permission = "write" }]
root = "nightscout/nocturne"
base_branch = "dev"
discover = "none"
"""
)

NOT_IN_TEAM = "You cannot start Demo tests. Starting Demo tests needs membership of the team"
UNCONFIRMED = (
    "You cannot start Demo tests. GitHub could not confirm your access just now, so nothing "
    "was started. Try again in a moment."
)


class Changing(FixtureGateway):
    """The invented GitHub, whose answers the test can change part by part: about people (or
    make those unreachable while the rest still answers), about one pull request (make reading
    it fail) and about repositories (made private since). Records every access question and
    every read of a pull request or a repository."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked: list[tuple] = []
        self.identity_down = False
        self.reads: list[tuple] = []
        self.pull_error: Exception | None = None
        self.private_now: set[str] = set()

    def get_repo(self, full_name):
        self.reads.append(("repo", full_name))
        info = super().get_repo(full_name)
        return replace(info, private=True) if info.full_name in self.private_now else info

    def _pull_read(self, *args):
        self.reads.append(("pull", *args))
        if self.pull_error is not None:
            raise self.pull_error

    def get_pull(self, full_name, number):
        self._pull_read(full_name, number)
        return super().get_pull(full_name, number)

    def get_pull_detail(self, full_name, number):
        self._pull_read(full_name, number)
        return super().get_pull_detail(full_name, number)

    def reads_of(self, kind: str) -> int:
        return sum(1 for read in self.reads if read[0] == kind)

    def _person(self, kind: str, *args):
        self.asked.append((kind, *args))
        if self.identity_down:
            raise GitHubUnavailable("GitHub is not reachable for this question.")

    def team_membership(self, org, team_slug, login):
        self._person("team", f"{org}/{team_slug}", login)
        return super().team_membership(org, team_slug, login)

    def repo_permission(self, full_name, login, user_token):
        self._person("permission", full_name, login)
        return super().repo_permission(full_name, login, user_token)


@pytest.fixture
def gw(use_gateway) -> Changing:
    """The invented GitHub, in which "someone" is in the team the first project's rule names."""
    return use_gateway(
        Changing.from_path(
            SHIPPED_FIXTURES,
            {"someone": Identity(teams={TEAM})},
            pulls_path=SHIPPED_PULL_FIXTURES,
        )
    )


@pytest.fixture
def me(client, gw, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    client.get("/strategies/")  # the gate checks, and saves the answers
    gw.asked.clear()
    return user


def kept(client, project: str) -> bool:
    """Whether the saved access decisions of the client's person let them start in `project`."""
    from django.contrib.auth import get_user_model

    from housekeeping.models import AccessDecision

    user = get_user_model().objects.get(pk=client.session["_auth_user_id"])
    row = AccessDecision.objects.get(login=user.get_username().lower(), kind="browser")
    return row.decisions[project]["allowed"]


def refusals(action: str = "start_refused") -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


# ---------------------------------------------------------------- the start


def test_a_start_asks_github_about_its_own_project_once_however_fresh_the_copy(
    client, gw, me, use_registry
):
    use_registry(TWO_PROJECTS)
    client.get("/strategies/")  # a copy for these projects
    gw.asked.clear()
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 302
    assert TestRun.objects.get().project_key == "demo"
    assert gw.asked == [("team", TEAM, "someone")]  # not the other project's rule


def test_someone_taken_out_of_the_team_since_the_last_check_cannot_start(
    client, gw, me, use_registry
):
    use_registry(TWO_PROJECTS)
    client.get("/strategies/")
    assert kept(client, "demo") is True
    gw.identities["someone"].teams.clear()
    # The confirm page only restates, from the copy; the start is the authority
    assert client.post(PR + "test/", START).status_code == 200
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 403
    assert NOT_IN_TEAM in body(response)
    assert not TestRun.objects.exists()
    [event] = refusals()
    assert event.login == "someone" and NOT_IN_TEAM in event.detail
    assert (event.project_key, event.repo, event.number) == ("demo", "jwoglom/TandemKit", 9004)
    # the saved answers now say the same, so the pages agree
    assert kept(client, "demo") is False


def test_a_start_whose_access_github_cannot_confirm_is_refused_and_starts_nothing(
    client, gw, me, use_registry
):
    use_registry(TWO_PROJECTS)
    client.get("/strategies/")
    gw.identity_down = True
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 403
    assert UNCONFIRMED in body(response)
    assert not TestRun.objects.exists()
    [event] = refusals()
    assert event.detail == UNCONFIRMED and event.project_key == "demo"
    # an outage takes nobody's access away: the copy stays as it was
    assert kept(client, "demo") is True


def test_the_command_to_copy_still_needs_no_access_to_start_tests(client, gw, me):
    """The shipped Trio strategy's command runner starts nothing, so no access is asked about,
    whether GitHub can answer or not."""
    gw.identity_down = True
    data = {"project": "trio", "strategy": "simulator", "runner": "command"}
    page = client.post(PR + "test/", data)
    assert page.status_code == 200 and "Run this test yourself" in body(page)
    refused = client.post(PR + "test/start/", data)
    assert refused.status_code == 400
    assert "Command to copy starts nothing here: it gives a command." in body(refused)
    assert gw.asked == []
    assert not TestRun.objects.exists()


def test_local_mode_decides_at_the_start_from_the_invented_people(local_client):
    """Offline, the access questions go to the invented GitHub's people, through the same
    functions: someone who may start Trio tests starts one, someone who may not is refused."""
    from tests.pulls_helpers import post, switch

    data = {"project": "trio", "strategy": "simulator", "runner": "actions"}
    assert post(local_client, PR + "test/start/", **data).status_code == 302
    switch(local_client, "another-example")  # may start Loop tests, not Trio
    response = post(local_client, PR + "test/start/", **data)
    assert response.status_code == 403
    assert "You cannot start Trio tests." in body(response)
    assert TestRun.objects.count() == 1


# ---------------------------------------------------------------- the pull request at the start


def unconfirmed_in(response) -> bool:
    return escape(PULL_UNCONFIRMED) in body(response)


@pytest.fixture
def opened(client, me, use_registry):
    """The run tests' small project, and its pull request opened once, so the pull request and
    its repository are saved (and fresh)."""
    use_registry(DEPLOYED)
    assert client.get(PR + "testing/").status_code == 200
    assert Repository.objects.filter(full_name="jwoglom/TandemKit", private=False).exists()


def test_a_start_reads_the_pull_request_and_its_repository_however_fresh_the_copy(
    client, gw, opened
):
    gw.reads.clear()
    assert client.post(PR + "test/start/", START).status_code == 302
    assert gw.reads == [("repo", "jwoglom/TandemKit"), ("pull", "jwoglom/TandemKit", 9004)]


def test_github_unreachable_at_the_start_refuses_and_starts_nothing(client, gw, opened):
    assert client.post(PR + "test/", START).status_code == 200
    simulate_outage(True)
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 503
    assert unconfirmed_in(response)
    assert 'name="f_note"' in body(response)  # the form again, to try once GitHub answers
    assert not TestRun.objects.exists()
    [event] = refusals()
    assert event.detail == PULL_UNCONFIRMED
    assert (event.login, event.project_key, event.repo, event.number) == (
        "someone",
        "demo",
        "jwoglom/TandemKit",
        9004,
    )


@pytest.mark.parametrize(
    "error", [GitHubUnavailable("GitHub is down"), NotFound("jwoglom/TandemKit#9004")]
)
def test_a_pull_request_github_cannot_read_at_the_start_is_refused_not_taken_from_the_copy(
    client, gw, opened, error
):
    gw.pull_error = error
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 503
    assert unconfirmed_in(response)
    assert not TestRun.objects.exists()
    [event] = refusals()
    assert event.detail == PULL_UNCONFIRMED and event.repo == "jwoglom/TandemKit"
    assert PullRequest.objects.get(number=9004).is_open  # the saved copy is left as it was
    assert event.pull == PullRequest.objects.get(number=9004)  # linked to the saved copy


def test_nothing_saved_and_github_unreachable_at_the_start_says_why_and_is_recorded(
    client, gw, me, use_registry
):
    use_registry(DEPLOYED)
    client.get("/strategies/")  # the session's copy of the access decisions, for these projects
    simulate_outage(True)
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 503
    assert unconfirmed_in(response)
    assert not TestRun.objects.exists() and not PullRequest.objects.exists()
    [event] = refusals()
    assert (event.detail, event.repo, event.number) == (
        PULL_UNCONFIRMED,
        "jwoglom/TandemKit",
        9004,
    )
    assert event.pull is None  # nothing saved to link to: the repository and number say which


def test_a_repository_made_private_since_it_was_saved_is_seen_at_the_start(client, gw, opened):
    gw.private_now = {"jwoglom/TandemKit"}
    response = client.post(PR + "test/start/", START)
    assert response.status_code == 403
    assert "cannot read this private repository" in body(response)
    assert not TestRun.objects.exists()
    assert Repository.objects.get(full_name="jwoglom/TandemKit").private is True


def test_local_mode_with_the_outage_switch_refuses_the_start(local_client):
    from tests.pulls_helpers import post

    data = {"project": "trio", "strategy": "simulator", "runner": "actions"}
    assert post(local_client, PR + "test/", **data).status_code == 200
    post(local_client, "/accounts/local/outage/", state="on", next="/")
    response = post(local_client, PR + "test/start/", **data)
    assert response.status_code == 503
    assert unconfirmed_in(response)
    # the form again, under a heading that says what could not be read
    html = body(response)
    assert "GitHub could not be reached just now, so this page shows what was last saved" in html
    assert 'name="f_agent_instructions"' in html
    assert not TestRun.objects.exists()
    assert refusals()[0].detail == PULL_UNCONFIRMED


# ---------------------------------------------------------------- the confirm page

SAVED_NOTE = "GitHub could not be reached, so this is the pull request as last saved ("


def test_the_confirm_page_says_when_it_shows_the_saved_copy(client, gw, opened):
    page = body(client.post(PR + "test/", START))
    assert SAVED_NOTE not in page
    gw.pull_error = GitHubUnavailable("GitHub is down")
    response = client.post(PR + "test/", START)
    assert response.status_code == 200
    page = body(response)
    assert f"{SAVED_NOTE}just now)." in page
    assert "Start test asks GitHub again, and starts nothing if GitHub cannot confirm" in page
    assert ">Start test</button>" in page  # the start decides


def test_the_confirm_page_says_how_old_the_saved_copy_is(client, gw, opened, clock):
    clock.advance(600)
    simulate_outage(True)
    page = body(client.post(PR + "test/", START))
    assert f"{SAVED_NOTE}10 minutes ago)." in page


# ---------------------------------------------------------------- cancel


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


def cancel(client, run):
    return client.post(f"/runs/{run.pk}/cancel/")


def test_cancel_asks_github_about_the_runs_project_now(client, gw, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me)
    assert cancel(client, run).status_code == 302
    assert driver.count("cancel") == 1
    assert gw.asked == [("team", TEAM, "someone")]


def test_someone_taken_out_of_the_team_cannot_cancel_and_the_refusal_is_recorded(
    client, gw, me, fake_pair
):
    driver, _ = fake_pair
    run = make_run(me)
    gw.identities["someone"].teams.clear()
    response = cancel(client, run)
    assert response.status_code == 403
    assert body(response) == CANCEL_NO_ACCESS
    assert driver.count("cancel") == 0
    run.refresh_from_db()
    assert run.cancelled_by_login == ""
    [event] = refusals("cancel_refused")
    assert (event.login, event.run_id, event.detail) == ("someone", run.pk, CANCEL_NO_ACCESS)
    assert event.pull_id == run.pull_id  # linked to the run's pull request
    assert not refusals("cancel")
    assert kept(client, "trio") is False


def test_a_cancel_whose_access_github_cannot_confirm_stops_nothing(client, gw, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me, state="in_progress")
    gw.identity_down = True
    response = cancel(client, run)
    assert response.status_code == 403
    assert body(response) == CANCEL_UNCONFIRMED
    assert driver.count("cancel") == 0
    run.refresh_from_db()
    assert run.cancelled_by_login == "" and run.state == "in_progress"
    [event] = refusals("cancel_refused")
    assert event.detail == CANCEL_UNCONFIRMED and event.run_id == run.pk
    assert kept(client, "trio") is True


# ---------------------------------------------------------------- once their GitHub token expired

SIGN_IN_FIRST = (
    "Sign in with GitHub again to start Demo tests: your last sign-in is too old to check your "
    "access with. Nothing was started."
)
FORM = PR + "testing/new/?project=demo&strategy=s"
SIGN_IN_BUTTON = 'action="/accounts/github/login/"'


@pytest.fixture
def own_token(client, gw, me, use_registry, monkeypatch):
    """The App is not installed on the project's repository, so only "someone"'s own token can
    say they may write to it. Their sign-in did, and the token has since expired."""
    use_registry(
        DEPLOYED.replace(
            'access = [{ team = "nightscout/trio-codeowners" }]',
            'access = [{ permission = "write" }]',
        )
    )
    gw.identities["someone"].permissions["nightscout/trio"] = "write"
    real = gw.repo_permission

    def asked_as(full_name, login, user_token):
        return real(full_name, login, user_token) if user_token else "none"

    monkeypatch.setattr(gw, "repo_permission", asked_as)
    monkeypatch.setattr(gw, "answers_permission", lambda name: False)
    access.save("someone", access.BROWSER, access.decide_all(gw, "someone", "ghu_own", {}))
    assert kept(client, "demo") is True


def sign_in_again(client):
    session = client.session
    session_token.store(session, "ghu_own", timezone.now() + timedelta(hours=8))
    session.save()


def test_a_start_only_a_new_sign_in_can_confirm_says_so_and_loses_no_access(client, own_token):
    page = client.get(FORM)
    assert page.status_code == 200
    assert "Sign in with GitHub again before you start" in body(page)
    assert SIGN_IN_BUTTON in body(page)
    assert f'name="next" value="{escape(FORM)}"' in body(page)

    response = client.post(PR + "test/start/", START)
    assert response.status_code == 403
    assert SIGN_IN_FIRST in body(response)
    assert f'name="next" value="{escape(FORM)}"' in body(response)
    assert not TestRun.objects.exists()
    [event] = refusals()
    assert event.detail == SIGN_IN_FIRST
    assert kept(client, "demo") is True

    sign_in_again(client)
    assert "before you start" not in body(client.get(FORM))
    assert client.post(PR + "test/start/", START).status_code == 302


def test_the_form_asks_for_no_sign_in_where_the_app_can_check(client, opened):
    page = body(client.get(FORM))
    assert SIGN_IN_BUTTON not in page


def test_a_cancel_only_a_new_sign_in_can_confirm_says_so_and_stops_nothing(
    client, me, own_token, fake_pair
):
    driver, _ = fake_pair
    run = make_run(me, state="in_progress", project_key="demo")
    response = cancel(client, run)
    assert response.status_code == 403
    assert CANCEL_SIGN_IN in body(response) and SIGN_IN_BUTTON in body(response)
    assert f'name="next" value="{run.path}"' in body(response)
    assert driver.count("cancel") == 0
    [event] = refusals("cancel_refused")
    assert event.detail == CANCEL_SIGN_IN and event.run_id == run.pk
    assert kept(client, "demo") is True

    sign_in_again(client)
    assert cancel(client, run).status_code == 302
    assert driver.count("cancel") == 1


def test_the_api_says_a_browser_session_has_to_sign_in_again(client, me, own_token, fake_pair):
    data = {"repo": "jwoglom/TandemKit", "number": 9004, "confirm": True, **START}
    response = client.post("/api/v1/runs/", data, content_type="application/json")
    assert (response.status_code, response.json()["code"]) == (403, "sign_in_again")
    assert response.json()["detail"] == SIGN_IN_FIRST
    run = make_run(me, state="in_progress", project_key="demo")
    response = client.post(f"/api/v1/runs/{run.pk}/cancel/")
    assert (response.status_code, response.json()["code"]) == (403, "sign_in_again")
