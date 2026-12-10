"""Extensibility acceptance tests (plan section 10), the pull request halves: 1, 5, 11 and 13."""

import pytest

from pulls.models import PullRequest
from tests.pulls_helpers import (
    NO_LOOP_TEST,
    PRIVATE_WITH_SECOND_STRATEGY,
    WITH_SECOND_STRATEGY,
    Spy,
    body,
    discover,
    gateway_from,
    listed_tests,
    shipped_data,
    switch,
    words_of,
)


@pytest.fixture(autouse=True)
def _loop_without_a_strategy(use_registry):
    """Written with Loop as the project that has no test (pulls_helpers.NO_LOOP_TEST); a test
    that needs another registry swaps it in over this one."""
    use_registry(NO_LOOP_TEST)


@pytest.fixture
def spy(db, use_gateway):
    data = shipped_data()
    data["repos"] += [
        # a fork of Trio's copy of a library that Loop's copy was forked from
        {"full_name": "example-dev/LoopKit", "parent": "loopandlearn/LoopKit"},
    ]
    data["pulls"] += [
        {
            "repo": "example-dev/LoopKit",
            "number": 5,
            "title": "A change to the library",
            "author": "example-dev",
        }
    ]
    spy = use_gateway(Spy(gateway_from(data)))
    discover()  # housekeeping, as before any page in a deployment
    spy.calls.clear()
    return spy


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


def go(client, link):
    """What the search box does with a pasted link."""
    return client.get("/search/", {"q": link})


def test_1_a_project_with_no_strategy_lists_its_pull_requests_and_says_so(local_client, spy):
    # the home page leaves them out
    home = page(local_client, "/all/")
    assert "Tidy the carb entry sheet layout" not in home
    assert "Reports page: keep the date range when switching tabs" not in home
    # (the tab bar's menus and the Filter menu fold too)
    below_tabs = home.split('class="list-refresh"', 1)[-1].split('class="toolbar-end"', 1)[-1]
    assert "no test set up yet" not in home and "<details" not in below_tabs
    # on the project's own page they are rows like any other, with nothing to start
    for path, title in (
        ("/p/loop/", "Tidy the carb entry sheet layout"),
        ("/p/nocturne/", "Reports page: keep the date range when switching tabs"),
    ):
        html = page(local_client, path)
        assert title in html and "No test set up</span>" in html
        assert "Test</a>" not in html and "View only" not in html
    # their pages render, with no picker and nothing to start
    for path in (
        "/pr/LoopKit/Loop/9010/testing/?project=loop",
        "/pr/nightscout/nocturne/9020/testing/",
    ):
        html = page(local_client, path)
        assert "No test is set up for this repository yet." in html
        assert listed_tests(html) == [] and "strategy-form" not in html


def test_5_a_shared_repository_offers_each_projects_strategies_and_access_separately(
    local_client, use_registry, spy
):
    use_registry(WITH_SECOND_STRATEGY)
    path = "/pr/loopandlearn/OmnipodKit/9005/testing/"  # public, listed by both projects
    # a Trio person: Trio's strategy is theirs, Loop's is view only
    html = page(local_client, path + "?project=trio")
    assert listed_tests(html) == [
        ("trio/simulator", True, True),
        ("loop/check", False, False),
    ]
    assert "You can start this: you are in nightscout/trio-codeowners" in html
    assert "View only. Starting Loop tests needs write access to LoopKit/LoopWorkspace." in html
    # a Loop person: the other way round, except that Trio's test still gives them its command
    # (it needs no access to start tests), but no autofill: that is for those who can start it
    switch(local_client, "another-example")
    html = page(local_client, path + "?project=trio")
    assert listed_tests(html) == [
        ("trio/simulator", True, False),
        ("loop/check", True, False),
    ]
    assert "You can start this: you have write access to LoopKit/LoopWorkspace" in html
    assert "View only. Starting Trio tests needs membership of the team" in html
    # and the list has one row for it, with each project's latest test named
    lists = page(local_client, "/all/")
    row = lists.split("#9005")[1].split('<div class="prrow">')[0]
    assert (
        'class="cell-project">Trio</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in row
    )
    assert (
        'class="cell-project">Loop</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in row
    )
    assert "Test</a>" not in row and "View only" not in row


def test_11_a_pull_request_opened_by_link_in_a_fork_resolves_through_its_nearest_listed_ancestor(
    local_client, use_registry, spy
):
    use_registry(WITH_SECOND_STRATEGY)
    # the fork of the library Trio lists (itself a fork of the one Loop lists)
    opened = go(local_client, "https://github.com/example-dev/LoopKit/pull/5")
    assert opened.status_code == 302 and opened["Location"] == "/pr/example-dev/LoopKit/5/"
    html = page(local_client, opened["Location"] + "testing/")
    assert "<span>Trio</span>" in html
    assert "Loop</span>" not in html  # not the root of the fork network
    assert (
        '<span class="tag"><span title="example-dev/LoopKit">example-dev&#x27;s fork</span></span>'
        in html
    )
    assert listed_tests(html) == [("trio/simulator", True, True)]  # the only strategy
    assert words_of(html, "trio/simulator").startswith("Trio · Simulator test")
    saved = PullRequest.objects.get(repository__full_name="example-dev/LoopKit", number=5)
    assert saved.title == "A change to the library"
    # the second fork: counts as the repository forked, in the role it has there
    opened = go(local_client, "https://github.com/example-dev/Trio/pull/12")
    html = page(local_client, opened["Location"] + "testing/")
    assert "<span>Trio</span>" in html
    assert listed_tests(html) == [("trio/simulator", True, True)]


def test_13_a_private_repository_needs_an_installation_and_a_strategy_that_can_read_it(
    local_client, use_registry, spy, clock
):
    use_registry(PRIVATE_WITH_SECOND_STRATEGY)
    link = "https://github.com/example-dev/private-kit/pull/1"
    gateway = spy.inner
    # not installed: a pasted link is unreadable, and the list does not name it
    assert "osaid-review cannot read this repository." in body(go(local_client, link))
    assert "example-dev/private-kit" not in page(local_client, "/")
    # installed (the fixture's way of saying so), and the person asks again
    gateway._repos["example-dev/private-kit"].installed = True
    gateway.pulls.append(
        type(gateway.pulls[0])(
            **{
                **gateway.get_pull("example-org/private-kit", 3).__dict__,
                "repo": "example-dev/private-kit",
                "number": 1,
            }
        )
    )
    clock.advance(61)  # an unreadable answer is checked again soon
    html = page(local_client, "/")
    assert "osaid-review cannot read this repository." not in html
    opened = go(local_client, link)
    assert opened.status_code == 302 and opened["Location"] == "/pr/example-dev/private-kit/1/"
    html = page(local_client, opened["Location"] + "testing/")
    # readable now, but a strategy only tests a private repository its machines can read: the
    # fork is not on any strategy's list. Trio's command, run with the person's own access, can.
    assert listed_tests(html) == [("trio/simulator", True, False), ("loop/check", False, False)]
    assert "GitHub Actions cannot read this private repository, so it cannot test it yet." in html
    assert "The Build check cannot read this private repository, so it cannot test it yet." in html
    # the original, which the first strategy lists, is testable with it and not with the other
    original = page(local_client, "/pr/example-org/private-kit/3/testing/?project=trio")
    assert listed_tests(original) == [
        ("trio/simulator", True, True),
        ("loop/check", False, False),
    ]
    assert "The Simulator test cannot read" not in original
    assert "The Build check cannot read this private repository" in original
