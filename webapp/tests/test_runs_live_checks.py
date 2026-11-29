"""What starting and cancelling a run ask GitHub there and then, rather than take from a copy: the
person's access to the one project concerned. If GitHub cannot answer, nothing is started or
stopped, and the refusal is on record."""

import pytest

from github import GitHubUnavailable
from github.fixtures import FixtureGateway, Identity
from runs.models import AuditEvent, TestRun
from runs.views import CANCEL_NO_ACCESS, CANCEL_UNCONFIRMED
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


class Revocable(FixtureGateway):
    """The invented GitHub, whose answers about people the test can change or make unreachable
    while the rest (repositories, pull requests) still answers. Records every access question."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked: list[tuple] = []
        self.identity_down = False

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
def gw(use_gateway) -> Revocable:
    """The invented GitHub, in which "someone" is in the team the first project's rule names."""
    return use_gateway(
        Revocable.from_path(
            SHIPPED_FIXTURES,
            {"someone": Identity(teams={TEAM})},
            pulls_path=SHIPPED_PULL_FIXTURES,
        )
    )


@pytest.fixture
def me(client, gw, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    client.get("/strategies/")  # the gate checks, and the session keeps the answers
    gw.asked.clear()
    return user


def kept(client, project: str) -> bool:
    """Whether the session's copy of the access decisions lets the person start in `project`."""
    return client.session["access"]["decisions"][project]["allowed"]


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
    # the session's copy now says the same, so the pages agree
    assert kept(client, "demo") is False
    assert "demo" not in client.session["access"]["allowed"]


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
