"""Your repositories: opening a pull request by its link, and the person's own forks."""

import pytest

from github.fixtures import FixtureGateway, simulate_outage
from pulls.models import PullRequest
from pulls.views import PULL_LINK
from tests.pulls_helpers import (
    FORKS_ON,
    WITH_ALL_STRATEGIES,
    Spy,
    body,
    gateway_from,
    post,
    shipped_data,
    switch,
)

OPEN = "/mine/"
GOOD = "https://github.com/example-dev/Trio/pull/12"


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(shipped_data())))


def open_link(client, link):
    return post(client, OPEN, link=link)


def mine(client):
    response = client.get(OPEN)
    assert response.status_code == 200
    return body(response)


# ---------------------------------------------------------------- the link pattern

REFUSED = {
    "another host": "https://example.com/example-dev/Trio/pull/12",
    "a look-alike host": "https://github.com.example.org/example-dev/Trio/pull/12",
    "a host in a user name": "https://user@github.com/example-dev/Trio/pull/12",
    "http": "http://github.com/example-dev/Trio/pull/12",
    "a capital in the host": "https://GitHub.com/example-dev/Trio/pull/12",
    "extra segments": "https://github.com/example-dev/Trio/pull/12/files",
    "two slashes at the end": "https://github.com/example-dev/Trio/pull/12//",
    "an encoded slash": "https://github.com/example-dev%2FTrio/x/pull/12",
    "an encoded character": "https://github.com/example-dev/Tr%69o/pull/12",
    "a query string": "https://github.com/example-dev/Trio/pull/12?diff=split",
    "a fragment": "https://github.com/example-dev/Trio/pull/12#issuecomment-1",
    "trailing junk": "https://github.com/example-dev/Trio/pull/12abc",
    "a trailing space": "https://github.com/example-dev/Trio/pull/12 ",
    "a leading space": " https://github.com/example-dev/Trio/pull/12",
    "a trailing newline": "https://github.com/example-dev/Trio/pull/12\n",
    "an inner space": "https://github.com/example-dev/Trio/pull/ 12",
    "an issue": "https://github.com/example-dev/Trio/issues/12",
    "no number": "https://github.com/example-dev/Trio/pull/",
    "a non-ASCII name": "https://github.com/é/Trio/pull/12",
    "a non-ASCII number": "https://github.com/example-dev/Trio/pull/١٢",
    "no scheme": "github.com/example-dev/Trio/pull/12",
    "a second link": GOOD + " " + GOOD,
    "nothing": "",
    "words": "the pull request I mean",
    "far too long": "https://github.com/example-dev/" + "x" * 400 + "/pull/12",
}


@pytest.mark.parametrize("link", REFUSED.values(), ids=REFUSED.keys())
def test_a_link_that_is_not_exactly_a_pull_request_is_refused_before_github_is_asked(
    local_client, use_registry, spy, link
):
    use_registry(FORKS_ON)
    mine(local_client)  # everything the page itself asks of GitHub is now saved
    spy.reset()
    saved = PullRequest.objects.count()
    response = open_link(local_client, link)
    assert response.status_code == 200
    assert "That does not look like a pull request link." in body(response)
    assert spy.calls == []  # nothing, not even the page's own questions, let alone the link's
    assert PullRequest.objects.count() == saved


def test_the_pattern_is_the_documented_one_and_nothing_looser():
    assert PULL_LINK.fullmatch("https://github.com/a-b/c.d_e/pull/1").groups() == (
        "a-b",
        "c.d_e",
        "1",
    )
    assert PULL_LINK.fullmatch("https://github.com/a/b/pull/1/")
    assert PULL_LINK.pattern == r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)/?"


# ---------------------------------------------------------------- opening by link


def test_a_pull_request_in_a_fork_is_opened_and_saved(local_client, use_registry, spy):
    use_registry(FORKS_ON)
    response = open_link(local_client, GOOD)
    assert response.status_code == 302
    assert response["Location"] == "/pr/example-dev/Trio/12/"
    saved = PullRequest.objects.get()
    assert (saved.repo, saved.number) == ("example-dev/Trio", 12)
    assert "Try a compact layout for the bolus sheet" in body(
        local_client.get(response["Location"])
    )
    # a trailing slash and another person's fork work the same
    assert open_link(local_client, GOOD + "/")["Location"] == "/pr/example-dev/Trio/12/"
    other = open_link(local_client, "https://github.com/sample-contributor/nocturne/pull/1")
    assert "was not found in sample-contributor/nocturne" in body(other)


def test_a_pull_request_in_a_projects_own_repository_opens_too(local_client, spy):
    response = open_link(local_client, "https://github.com/nightscout/Trio/pull/9001")
    assert response["Location"] == "/pr/nightscout/Trio/9001/"
    response = open_link(local_client, "https://github.com/NIGHTSCOUT/trio/pull/9001")
    assert response["Location"] == "/pr/nightscout/Trio/9001/"  # in GitHub's case


def test_a_repository_in_no_project_is_refused_with_the_reason(local_client, spy):
    for link in (
        "https://github.com/example-dev/sample-cli-tool/pull/1",
        "https://github.com/example-org/sample-docs-site/pull/1",
    ):
        html = body(open_link(local_client, link))
        assert (
            "This repository is not part of any project here, and is not a fork of one. "
            'See <a href="/strategies/">Test strategies</a> for what is covered.'
        ) in html
    assert not PullRequest.objects.filter(number=1).exists()


def test_a_fork_of_a_project_that_takes_no_forks_is_refused_with_that_reason(local_client, spy):
    # shipped config: Trio takes no forks. "Not a fork of one" would be false here.
    html = body(open_link(local_client, GOOD))
    assert (
        "This is a fork of nightscout/Trio. Pull requests in forks of Trio are not offered" in html
    )
    assert "is not a fork of one" not in html
    assert not PullRequest.objects.filter(number=12, repo="example-dev/Trio").exists()


def test_a_repository_osaid_review_cannot_read_gets_the_install_message(local_client, spy):
    for link in (
        "https://github.com/example-dev/TandemKit/pull/1",  # private, not installed
        "https://github.com/nobody/nothing/pull/1",  # not there at all
    ):
        html = body(open_link(local_client, link))
        assert (
            "osaid-review cannot read this repository. It may be private: its owner can install "
            "osaid-review on it from GitHub, then try again."
        ) in html
        assert 'href="https://github.com/apps/osaid-review/installations/new"' in html


def test_a_missing_pull_request_and_an_outage_have_their_own_words(local_client, use_registry, spy):
    use_registry(FORKS_ON)
    assert "That pull request was not found in example-dev/Trio." in body(
        open_link(local_client, "https://github.com/example-dev/Trio/pull/999")
    )
    local_client.get("/strategies/")
    simulate_outage(True)
    html = body(open_link(local_client, "https://github.com/example-dev/Trio/pull/998"))
    assert "GitHub could not be reached just now. Try again in a moment." in html


def test_opening_needs_the_csrf_token(local_client, spy):
    local_client.get(OPEN)
    spy.reset()
    assert local_client.post(OPEN, {"link": GOOD}).status_code == 403
    assert spy.calls == []


# ---------------------------------------------------------------- the person's own forks


def test_the_person_sees_their_own_forks_that_belong_to_a_project(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    html = mine(local_client)
    assert 'aria-current="page">Your repositories</a>' in html
    # a fork of a repository that takes forks: the person can start tests there
    trio = (
        html.split(">example-dev/Trio</h3>")[1]
        .split("</section>")[0]
        .split("example-dev/nocturne")[0]
    )
    assert '<span class="tag">fork of nightscout/Trio</span>' in trio
    assert '<span class="tag">Trio</span>' in trio and '<span class="muted">1 open</span>' in trio
    assert "Try a compact layout for the bolus sheet" in trio
    assert 'href="/pr/example-dev/Trio/12/?project=trio#test">Test</a>' in trio
    assert "Not tested" in trio
    # one where they cannot: view only, and why
    nocturne = html.split(">example-dev/nocturne</h3>")[1]
    assert '<span class="tag">fork of nightscout/nocturne</span>' in nocturne
    assert (
        "Draft: glucose chart colour options" in nocturne
        and '<span class="tag">Draft</span>' in nocturne
    )
    assert "View only" in nocturne
    assert (
        "Starting Nocturne tests needs write access to nightscout/nocturne. "
        "Owning this fork does not count."
    ) in nocturne
    # the private fork the app is not installed on is not listed (GitHub does not say it exists)
    assert "example-dev/TandemKit" not in html
    assert "4 of your other repositories are not part of any project and are not shown." in html
    assert "A private repository is not listed until osaid-review is installed on it." in html


def test_forks_the_projects_do_not_take_are_counted_not_listed(local_client, spy):
    html = mine(local_client)  # shipped config: Trio takes no forks
    assert ">example-dev/Trio</h3>" not in html
    assert ">example-dev/nocturne</h3>" in html
    assert "5 of your other repositories are not part of any project and are not shown." in html
    assert "No test set up" in html.split(">example-dev/nocturne</h3>")[1]


def test_everyone_sees_only_their_own_forks(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    switch(local_client, "sample-contributor")
    html = mine(local_client)
    assert ">sample-contributor/Trio</h3>" in html and ">sample-contributor/nocturne</h3>" in html
    assert "example-dev/" not in html
    # a private fork the app is installed on is listed, for both projects that list its parent
    kit = html.split(">sample-contributor/TandemKit</h3>")[1]
    assert '<span class="tag">fork of jwoglom/TandemKit</span>' in kit
    assert '<span class="tag">Trio</span>' in kit and '<span class="tag">Loop</span>' in kit
    assert "Pump settings: tidy the row labels" in kit
    # two projects' answers on one row, each named
    assert 'class="muted cell-project">Trio</span>' in kit
    assert 'class="muted cell-project">Loop</span>' in kit
    assert "Starting Loop tests needs write access to LoopKit/LoopWorkspace." in kit
    assert "Owning this fork does not count." in kit


def test_a_private_fork_osaid_review_cannot_read_is_named_with_how_to_fix_it(
    local_client, use_registry, use_gateway
):
    use_registry(WITH_ALL_STRATEGIES)

    class Leaky(FixtureGateway):
        """Lists a private fork GitHub would show its owner but the app cannot read."""

        def user_forks(self, login, user_token):
            hidden = self._repos["example-dev/tandemkit"].info
            return [*super().user_forks(login, user_token), hidden]

    data = shipped_data()
    plain = gateway_from(data)
    leaky = Leaky(list(plain._repos.values()), plain.pulls, plain.installed_orgs, plain.identities)
    use_gateway(leaky)
    html = mine(local_client)
    block = html.split(">example-dev/TandemKit</h3>")[1].split("</section>")[0]
    assert '<span class="tag">fork of jwoglom/TandemKit</span>' in block
    assert (
        "osaid-review cannot read this private repository. Install osaid-review on it to list "
        "its pull requests here."
    ) in block
    assert 'href="https://github.com/apps/osaid-review/installations/new"' in block
    assert (
        "To test its pull requests, the machines of the strategy you choose must be able to "
        "read it too."
    ) in block
    assert " open</span>" not in block.split("</div>")[0]  # no count: its pull requests are unread
    assert html.count("cannot read this private repository") == 1


def test_the_list_of_forks_is_kept_for_ten_minutes_and_refresh_asks_again(
    local_client, use_registry, spy, clock
):
    use_registry(WITH_ALL_STRATEGIES)
    mine(local_client)
    mine(local_client)
    assert spy.count("user_forks") == 1
    clock.advance(599)
    mine(local_client)
    assert spy.count("user_forks") == 1
    clock.advance(2)
    mine(local_client)
    assert spy.count("user_forks") == 2
    response = post(local_client, OPEN)  # the Refresh button
    assert response.status_code == 200 and spy.count("user_forks") == 3
    # each person has their own
    switch(local_client, "sample-contributor")
    mine(local_client)
    assert spy.count("user_forks") == 4
    assert spy.calls[-1][:3] != ("user_forks", "example-dev", None)


def test_the_forks_pull_requests_are_read_now_and_then_not_every_time(
    local_client, use_registry, spy, clock
):
    use_registry(WITH_ALL_STRATEGIES)
    mine(local_client)
    assert sorted(c[1] for c in spy.calls if c[0] == "list_open_pulls") == [
        "example-dev/Trio",
        "example-dev/nocturne",
    ]
    spy.reset()
    mine(local_client)
    assert spy.count("list_open_pulls") == 0
    clock.advance(181)
    mine(local_client)
    assert spy.count("list_open_pulls") == 2


def test_an_outage_when_listing_forks_says_so(local_client, use_registry, spy, clock):
    use_registry(WITH_ALL_STRATEGIES)
    local_client.get("/strategies/")
    simulate_outage(True)
    html = mine(local_client)
    assert "GitHub could not be reached just now. Your repositories are not listed." in html
    assert "Paste a pull request link" in html  # the rest of the page works


def test_a_person_with_no_forks_in_any_project_is_told_so(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    switch(local_client, "another-example")
    html = mine(local_client)
    assert "None of your repositories is a fork of a project's repository." in html
    assert "Private repositories" in html  # the standing note is always there
