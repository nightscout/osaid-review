"""Your repositories: the person's own forks that belong to a project, and their pull requests."""

import re
from html import unescape

import pytest

from github.fixtures import FixtureGateway, simulate_outage
from pulls.models import Repository
from tests.pulls_helpers import (
    NO_FORKS,
    PRIVATE_WITH_ALL_STRATEGIES,
    WITH_ALL_STRATEGIES,
    Spy,
    body,
    gateway_from,
    post,
    shipped_data,
    switch,
)

OPEN = "/mine/"


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(shipped_data())))


def mine(client):
    response = client.get(OPEN)
    assert response.status_code == 200
    html = body(response)
    assert "{#" not in html and "#}" not in html
    return html


def row(html, number):
    """The markup of one pull request's row."""
    start = html.index(f'<span class="muted mono">#{number}</span>')
    ends = [html.find(m, start) for m in ('<div class="prrow">', '<p class="hint">', "</main>")]
    return html[html.rindex('<div class="prrow">', 0, start) : min(e for e in ends if e != -1)]


def chips(html):
    """The fork chips, as (repository, parent) pairs: the full names, which are the titles."""
    return [(fork, parent) for fork, _, parent, _ in chip_words(html)]


def chip_words(html):
    """The fork chips as (fork's title, what it says, parent's title, what it says)."""
    block = html.split('class="fork-chips"')[1].split("</ul>")[0]
    return [
        tuple(unescape(part) for part in m)
        for m in re.findall(
            r'<li class="fork-chip"><span class="mono"><span title="([^"]+)">([^<]+)</span></span>'
            r'(?: <span class="muted">of <span class="mono"><span title="([^"]+)">([^<]+)</span>)?',
            block,
        )
    ]


def test_the_person_sees_their_own_forks_that_belong_to_a_project(local_client, use_registry, spy):
    use_registry(PRIVATE_WITH_ALL_STRATEGIES)
    html = mine(local_client)
    assert 'aria-current="page">Your repositories</a>' in html
    assert chips(html) == [
        ("example-dev/nocturne", "nightscout/nocturne"),
        ("example-dev/Trio", "nightscout/Trio"),
    ]
    # each chip says whose fork it is and of which repository, by name; the titles are full names
    assert [(w[1], w[3]) for w in chip_words(html)] == [
        ("example-dev's fork", "nocturne"),
        ("example-dev's fork", "Trio"),
    ]
    assert "example-dev/Trio</" not in html and "nightscout/Trio</" not in html
    # a fork of a repository that takes forks: the person can start tests there
    trio = row(html, 12)
    assert "Try a compact layout for the bolus sheet" in trio
    assert "Test</a>" not in trio  # started on the pull request's Agentic testing tab
    assert "Not tested" in trio and "Needs a test" not in trio
    assert "+10" in trio and "Checks passed" in trio  # the facts are read for forks too
    # one where they cannot: view only, and why
    nocturne = row(html, 3)
    assert "Draft: glucose chart colour options" in nocturne
    assert '<span class="tag">Draft</span>' in nocturne and "Needs a test" not in nocturne
    assert "View only" not in nocturne and "Test</a>" not in nocturne
    assert (
        '<p class="hint">Starting Nocturne tests needs write access to nightscout/nocturne. '
        "Owning this fork does not count.</p>"
    ) in html
    # the private fork the app is not installed on is not listed (GitHub does not say it exists)
    assert "example-dev/private-kit" not in html
    assert "A private repository" not in html
    assert "Private forks are listed once osaid-review is installed on them." in html
    assert "Open by link" not in html and "Paste a pull request link" not in html
    assert 'name="link"' not in html


def test_forks_the_projects_do_not_take_are_not_listed(local_client, spy):
    html = mine(local_client)  # shipped config: Trio takes no forks
    assert chips(html) == [("example-dev/nocturne", "nightscout/nocturne")]
    assert "Try a compact layout" not in html
    assert "No test set up</span>" in row(html, 3)


def test_everyone_sees_only_their_own_forks(local_client, use_registry, spy):
    use_registry(PRIVATE_WITH_ALL_STRATEGIES)
    switch(local_client, "sample-contributor")
    html = mine(local_client)
    assert chips(html) == [
        ("sample-contributor/nocturne", "nightscout/nocturne"),
        ("sample-contributor/private-kit", "example-org/private-kit"),
        ("sample-contributor/Trio", "nightscout/Trio"),
    ]
    assert "example-dev/" not in html
    # a private fork the app is installed on is listed, for both projects that list its parent
    kit = row(html, 7)
    assert "Pump settings: tidy the row labels" in kit
    # two projects' answers on one row, each named
    assert (
        'class="cell-project">Trio</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in kit
    )
    assert (
        'class="cell-project">Loop</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in kit
    )
    assert "Starting Loop tests needs write access to LoopKit/LoopWorkspace." in html
    assert "Owning this fork does not count." in html


def test_a_private_fork_osaid_review_cannot_read_is_named_with_how_to_fix_it(
    local_client, use_registry, use_gateway
):
    use_registry(PRIVATE_WITH_ALL_STRATEGIES)

    class Leaky(FixtureGateway):
        """Lists a private fork GitHub would show its owner but the app cannot read."""

        def user_forks(self, login, user_token):
            hidden = self._repos["example-dev/private-kit"].info
            return [*super().user_forks(login, user_token), hidden]

    data = shipped_data()
    plain = gateway_from(data)
    leaky = Leaky(list(plain._repos.values()), plain.pulls, plain.installed_orgs, plain.identities)
    use_gateway(leaky)
    html = mine(local_client)
    assert ("example-dev/private-kit", "example-org/private-kit") in chips(html)
    chip = html.split('<span title="example-dev/private-kit">')[1].split("</li>")[0]
    assert 'href="https://github.com/apps/osaid-review/installations/new"' in chip
    assert "Install on GitHub" in chip
    # its pull requests are unread: there is nothing of it among the rows
    assert 'title="example-dev/private-kit"' not in html.split('class="prlist"')[1]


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


def test_the_forks_pull_requests_and_facts_are_read_now_and_then_not_every_time(
    local_client, use_registry, spy, clock
):
    use_registry(WITH_ALL_STRATEGIES)
    mine(local_client)
    expected = ["example-dev/Trio", "example-dev/nocturne"]
    assert sorted(c[1] for c in spy.calls if c[0] == "list_open_pulls") == expected
    assert sorted(c[1] for c in spy.calls if c[0] == "row_facts") == expected
    spy.reset()
    mine(local_client)
    assert spy.count("list_open_pulls") == 0
    clock.advance(181)
    mine(local_client)
    assert spy.count("list_open_pulls") == 2


def test_refresh_shares_the_lists_cooldown(local_client, use_registry, spy, clock):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(post(local_client, OPEN))
    assert "Refreshed" not in html
    spy.reset()
    clock.advance(15)
    html = body(post(local_client, OPEN))
    assert spy.count("user_forks") == 1  # the person's own forks are asked for again
    assert spy.count("list_open_pulls") == 0 and spy.count("row_facts") == 0
    assert "Refreshed 15 seconds ago · " in html.split('class="list-refresh"')[1]
    assert "{#" not in html and "#}" not in html
    spy.reset()
    clock.advance(46)
    html = body(post(local_client, OPEN))
    assert spy.count("list_open_pulls") == 2 and spy.count("row_facts") == 2
    assert "Refreshed" not in html


def test_an_outage_when_listing_forks_says_so(local_client, use_registry, spy, clock):
    use_registry(WITH_ALL_STRATEGIES)
    local_client.get("/strategies/")
    simulate_outage(True)
    html = mine(local_client)
    assert "GitHub could not be reached just now. Your repositories are not listed." in html
    assert "Private forks are listed once" in html  # the rest of the page works


def test_a_person_with_no_forks_in_any_project_is_told_so(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    switch(local_client, "another-example")
    html = mine(local_client)
    assert "None of your repositories is a fork of a project's repository." in html
    assert "Private forks are listed once" in html  # the standing note is always there


def test_with_no_project_taking_forks_no_fork_is_looked_up(local_client, use_registry, spy):
    use_registry(NO_FORKS)
    html = mine(local_client)
    assert "None of your repositories is a fork of a project's repository." in html
    assert spy.count("user_forks") == 1
    assert [c[0] for c in spy.calls if c[0] in ("get_repo", "list_open_pulls")] == []
    assert not Repository.objects.filter(resolved_at__isnull=False).exists()


def test_a_fork_a_project_lists_itself_is_shown_when_no_project_takes_forks(
    local_client, use_registry, spy
):
    extra = 'extra_repos = ["jwoglom/TandemKit"]'
    use_registry(
        NO_FORKS.replace(extra, 'extra_repos = ["jwoglom/TandemKit", "example-dev/Trio"]', 1)
    )
    html = mine(local_client)
    assert chips(html) == [("example-dev/Trio", "nightscout/Trio")]
    assert "Try a compact layout for the bolus sheet" in row(html, 12)
    assert spy.count("get_repo") == 0
    assert list(
        Repository.objects.filter(resolved_at__isnull=False).values_list("full_name", flat=True)
    ) == ["example-dev/Trio"]


def fork_of_a_fork_gateway():
    """The shipped data, and a fork of the person's whose parent is itself a fork of Trio."""
    data = shipped_data()
    data["repos"] += [
        {"full_name": "example-dev/Trio-twice", "parent": "another-org/Trio"},
        {"full_name": "another-org/Trio", "parent": "nightscout/Trio"},
    ]
    return Spy(gateway_from(data))


def test_each_forks_parents_come_with_the_one_forks_query(local_client, use_registry, use_gateway):
    use_registry(WITH_ALL_STRATEGIES)  # every project takes forks
    spy = use_gateway(fork_of_a_fork_gateway())
    html = mine(local_client)
    assert chips(html) == [
        ("example-dev/nocturne", "nightscout/nocturne"),
        ("example-dev/Trio", "nightscout/Trio"),
        ("example-dev/Trio-twice", "another-org/Trio"),
    ]
    assert spy.count("user_forks") == 1 and spy.count("get_repo") == 0  # no parent asked about
    twice = Repository.objects.get(full_name="example-dev/Trio-twice")
    assert (twice.chain, twice.ancestor) == (
        ["another-org/Trio", "nightscout/Trio"],
        "nightscout/Trio",
    )
    # forks that cannot belong to any project are not looked up at all
    assert sorted(
        Repository.objects.filter(resolved_at__isnull=False).values_list("full_name", flat=True)
    ) == [
        "example-dev/Trio",
        "example-dev/Trio-twice",
        "example-dev/nocturne",
    ]
    # the forks kept in the session still carry their parents
    Repository.objects.update(resolved_at=None)
    spy.reset()
    assert chips(mine(local_client)) == chips(html)
    assert spy.count("user_forks") == 0 and spy.count("get_repo") == 0


def test_a_private_fork_costs_one_call_for_itself_and_none_for_its_parents(
    local_client, use_registry, spy
):
    use_registry(PRIVATE_WITH_ALL_STRATEGIES)
    switch(local_client, "sample-contributor")
    spy.reset()
    html = mine(local_client)
    assert ("sample-contributor/private-kit", "example-org/private-kit") in chips(html)
    assert [c[:2] for c in spy.calls if c[0] == "get_repo"] == [
        ("get_repo", "sample-contributor/private-kit")
    ]


def test_forks_with_nothing_open_say_so(local_client, use_registry, use_gateway):
    use_registry(WITH_ALL_STRATEGIES)
    data = shipped_data()
    data["pulls"] = [p for p in data["pulls"] if not p["repo"].startswith("example-dev/")]
    use_gateway(gateway_from(data))
    html = mine(local_client)
    assert "No open pull requests in your forks." in html
    assert chips(html)
