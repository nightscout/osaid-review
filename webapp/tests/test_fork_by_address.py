"""A pull request in a fork of a project that takes no forks, opened by its address (a pasted link,
GitHub's address on this server, or /pr/...): shown when the fork is public and its owner may use
osaid-review themselves, with nothing offered on it (no test, autofill or agentic review), and
refused otherwise. Trio, as shipped, takes no forks; example-dev is in its team, no-access-example
passes no project's rule."""

import pytest
from django.contrib.auth.models import Group

from accounts import access, grants
from github.fixtures import simulate_outage
from osaid_review import caching
from pulls import lookup
from pulls.membership import Member, Resolution
from pulls.models import PullRequest, Repository
from pulls.views import UNREACHABLE
from reviews.models import AgenticReview
from runs.models import AuditEvent, TestRun
from tests.pulls_helpers import (
    STRANGER_FORK,
    Spy,
    body,
    gateway_from,
    post,
    shipped_data,
    with_stranger_fork,
)

FORK = "/pr/example-dev/Trio/12/"
LINK = "https://github.com/example-dev/Trio/pull/12"
TITLE = "Try a compact layout for the bolus sheet"
REASON = "Pull requests in forks of Trio are not offered for testing here."
STRANGER = f"/pr/{STRANGER_FORK}/5/"
REFUSED = (
    "This is no-access-example&#x27;s fork of nightscout/Trio. Pull requests in forks of Trio are "
    "not offered for testing here, and open here only in a public fork whose owner can use "
    "osaid-review."
)


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(with_stranger_fork(shipped_data()))))


def search(client, query):
    return client.get("/search/", {"q": query})


def forget_owner(login: str) -> None:
    caching.delete(caching.key(lookup.OWNER_KEY, login.lower()))


# ---------------------------------------------------------------- whose forks open


def test_a_link_opens_a_fork_whose_owner_may_use_osaid_review(local_client, spy):
    response = search(local_client, LINK)
    assert response.status_code == 302 and response["Location"] == FORK
    html = body(local_client.get(FORK))
    assert TITLE in html
    assert "<span>Trio</span>" in html  # shown under the project of the repository it forks
    pr = PullRequest.objects.get(repository__full_name="example-dev/Trio")
    assert pr.number == 12
    # nothing about projects is saved for it: the lists and the API go by that
    assert Repository.objects.get(full_name="example-dev/Trio").memberships == []


def test_githubs_address_opens_it_too_and_every_tab_reads(local_client, spy):
    response = local_client.get("/example-dev/Trio/pull/12/files")
    assert response.status_code == 302 and response["Location"] == FORK + "files/"
    for tab in ("", "commits/", "files/", "checks/", "review/", "testing/"):
        assert local_client.get(FORK + tab).status_code == 200, tab


def test_a_fork_whose_owner_may_not_use_osaid_review_is_still_refused(local_client, spy):
    response = search(local_client, f"https://github.com/{STRANGER_FORK}/pull/5")
    assert response.status_code == 200
    assert REFUSED in body(response)
    response = local_client.get(f"/{STRANGER_FORK}/pull/5")
    assert response.status_code == 404 and REFUSED in body(response)
    assert local_client.get(STRANGER).status_code == 404
    assert not PullRequest.objects.filter(repository__full_name=STRANGER_FORK).exists()


def test_an_administrators_grant_counts_for_the_owner(local_client, spy, django_user_model):
    owner = django_user_model.objects.create_user("no-access-example")
    grants.sync()
    Group.objects.filter(permissions=grants.permission("trio")).order_by("pk")[0].user_set.add(
        owner
    )
    html = body(local_client.get(STRANGER))
    assert "A bigger bolus button" in html


def test_the_owners_access_is_asked_once_then_kept(local_client, spy):
    assert local_client.get(FORK).status_code == 200
    # the owner's access, read from GitHub
    assert ("team_membership", "nightscout", "trio-codeowners", "example-dev") in spy.calls
    spy.reset()
    assert local_client.get(FORK + "commits/").status_code == 200
    assert spy.count("team_membership") == 0 and spy.count("repo_permission") == 0


def test_github_down_while_asking_about_the_owner_shows_nothing(local_client, spy):
    assert local_client.get(FORK).status_code == 200  # the repository and the pull request saved
    forget_owner("example-dev")
    simulate_outage(True)
    assert local_client.get(FORK).status_code == 503
    assert UNREACHABLE in body(search(local_client, LINK))
    simulate_outage(False)
    assert local_client.get(FORK).status_code == 200


# ---------------------------------------------------------------- nothing offered on it


def test_the_testing_tab_says_why_there_is_no_test(local_client, spy):
    html = body(local_client.get(FORK + "testing/"))
    assert REASON in html
    assert "No test is set up" not in html and "data-test=" not in html
    assert "Autofill" not in html
    response = local_client.get(FORK + "testing/new/?project=trio&strategy=simulator")
    assert response.status_code == 404


def test_a_test_cannot_be_confirmed_or_started(local_client, spy):
    local_client.get(FORK)
    for path in (FORK + "test/", FORK + "test/start/"):
        response = post(local_client, path, project="trio", strategy="simulator")
        assert response.status_code == 403, path
        assert REASON in body(response), path
    assert not TestRun.objects.exists()
    refused = AuditEvent.objects.filter(action=AuditEvent.START_REFUSED)
    assert [event.detail for event in refused] == [REASON, REASON]


def test_no_autofill_and_no_agentic_review(local_client, spy, monkeypatch):
    from reviews import runner

    monkeypatch.setattr(runner, "spawn", lambda review: None)
    local_client.get(FORK)
    response = post(local_client, FORK + "testing/autofill/", project="trio", strategy="simulator")
    assert response.status_code == 403
    html = body(local_client.get(FORK + "review/"))
    assert "Run agentic review" not in html
    assert "Agentic review is not offered on pull requests in forks of this project." in html
    assert post(local_client, FORK + "review/", project="trio").status_code == 403
    assert not AgenticReview.objects.exists()


def test_the_lists_and_the_api_leave_it_out(local_client, spy):
    local_client.get(FORK)
    assert TITLE not in body(local_client.get("/all/"))
    listed = local_client.get("/api/v1/pulls/", {"state": "all", "repo": "example-dev/Trio"})
    assert listed.status_code == 200 and listed.json()["results"] == []


# ---------------------------------------------------------------- the checks themselves


def _resolution(**facts) -> Resolution:
    fields = {
        "repo": "example-dev/Trio",
        "readable": True,
        "private": False,
        "fork": True,
        "parent": "nightscout/Trio",
        "members": (),
        "ancestor": "nightscout/Trio",
    }
    return Resolution(**{**fields, **facts})


@pytest.mark.parametrize(
    "facts",
    [
        {"private": True},  # a private fork, even one osaid-review can read
        {"readable": False},
        {"fork": False},
        {"ancestor": ""},  # not a fork of anything a project lists
        {"members": (Member("loop", "other", "jwoglom/TandemKit"),)},  # belongs already
    ],
)
def test_only_a_public_fork_that_belongs_to_nothing_is_shown(db, spy, facts):
    from pulls.membership import Listings

    given = _resolution(**facts)
    assert lookup.shown_by_address(given, Listings.load(gateway=spy), spy) is given
    assert spy.count("team_membership") == 0  # its owner is not asked about


def test_a_shown_fork_counts_as_its_ancestor_and_offers_nothing(db, spy):
    from pulls.access import applicable
    from pulls.membership import Listings
    from registry import get_registry

    shown = lookup.shown_by_address(_resolution(), Listings.load(gateway=spy), spy)
    assert shown.project_keys == ("trio",) and shown.forks_off
    (member,) = shown.members
    assert (member.counts_as, member.role, member.forks_off) == ("nightscout/Trio", "root", True)
    assert applicable(get_registry().project("trio"), member) == []


def test_may_use_is_the_gates_answer_without_the_persons_token(db, use_gateway):
    gateway = use_gateway(gateway_from(shipped_data()))
    assert access.may_use(gateway, "example-dev") is True  # Trio's team
    assert access.may_use(gateway, "sample-contributor") is True
    assert access.may_use(gateway, "no-access-example") is False
    assert access.may_use(gateway, "example-org") is False  # an organisation is no one
