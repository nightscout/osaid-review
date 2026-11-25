"""Extensibility acceptance tests (plan section 10), the pull request halves: 1, 5, 11 and 13."""

import re

import pytest

from pulls.models import PullRequest
from tests.pulls_helpers import (
    WITH_SECOND_STRATEGY,
    Spy,
    body,
    gateway_from,
    post,
    shipped_data,
    switch,
)


@pytest.fixture
def spy(use_gateway):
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
    return use_gateway(Spy(gateway_from(data)))


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


def radios(html):
    """(value, checked, disabled) of each strategy option, in order."""
    return [
        (m.group(1), " checked" in m.group(2), " disabled" in m.group(2))
        for m in re.finditer(r'<input type="radio" name="strategy" value="([^"]*)"([^>]*)>', html)
    ]


def test_1_a_project_with_no_strategy_lists_its_pull_requests_and_says_so(local_client, spy):
    html = page(local_client, "/")
    loop = html.split('id="group-loop"')[1].split('id="group-nocturne"')[0]
    nocturne = html.split('id="group-nocturne"')[1]
    assert "Tidy the carb entry sheet layout" in loop
    assert "Reports page: keep the date range when switching tabs" in nocturne
    for part in (loop, nocturne):
        assert '<span class="tag">No test set up yet</span>' in part
        assert "No test set up</span>" in part
        assert "Test</a>" not in part
    # their pages render, with no picker and nothing to start
    for path in ("/pr/LoopKit/Loop/9010/?project=loop", "/pr/nightscout/nocturne/9020/"):
        html = page(local_client, path)
        assert "No test is set up for this repository yet." in html
        assert 'type="radio"' not in html and "strategy-form" not in html


def test_5_a_shared_repository_offers_each_projects_strategies_and_access_separately(
    local_client, use_registry, spy
):
    use_registry(WITH_SECOND_STRATEGY)
    path = "/pr/loopandlearn/OmnipodKit/9005/"  # public, listed by both projects
    # a Trio person: Trio's strategy is theirs, Loop's is view only
    html = page(local_client, path + "?project=trio")
    assert radios(html) == [
        ("trio/simulator", True, False),
        ("loop/check", False, True),
    ]
    assert "You can start this: you are in nightscout/trio-codeowners" in html
    assert "View only. Starting Loop tests needs write access to LoopKit/LoopWorkspace." in html
    # a Loop person: the other way round
    switch(local_client, "another-example")
    html = page(local_client, path + "?project=trio")
    assert radios(html) == [
        ("trio/simulator", False, True),
        ("loop/check", True, False),
    ]
    assert "You can start this: you have write access to LoopKit/LoopWorkspace" in html
    assert "View only. Starting Trio tests needs membership of the team" in html
    # and the lists say the same on each project's copy of the row
    lists = page(local_client, "/")
    trio = lists.split('id="group-trio"')[1].split('id="group-loop"')[0]
    loop = lists.split('id="group-loop"')[1].split('id="group-nocturne"')[0]
    assert "View only" in trio.split("#9005")[1].split("</div>\n</div>")[0]
    assert "Test</a>" in loop.split("#9005")[1].split("</div>\n</div>")[0]
    assert trio.count("also in Loop") == 2 and loop.count("also in Trio") == 2


def test_11_a_pull_request_opened_by_link_in_a_fork_resolves_through_its_nearest_listed_ancestor(
    local_client, use_registry, spy
):
    use_registry(WITH_SECOND_STRATEGY)
    # the fork of the library Trio lists (itself a fork of the one Loop lists)
    opened = post(local_client, "/mine/", link="https://github.com/example-dev/LoopKit/pull/5")
    assert opened.status_code == 302 and opened["Location"] == "/pr/example-dev/LoopKit/5/"
    html = page(local_client, opened["Location"])
    assert '<span class="tag">Trio</span>' in html
    assert '<span class="tag">Loop</span>' not in html  # not the root of the fork network
    assert '<span class="tag">fork of loopandlearn/LoopKit</span>' in html
    assert radios(html) == [("trio/simulator", True, False)]
    assert "Trio · Simulator test" in html
    saved = PullRequest.objects.get(repo="example-dev/LoopKit", number=5)
    assert saved.title == "A change to the library"
    # the second fork: counts as the repository forked, in the role it has there
    opened = post(local_client, "/mine/", link="https://github.com/example-dev/Trio/pull/12")
    html = page(local_client, opened["Location"])
    assert '<span class="tag">Trio</span>' in html
    assert radios(html) == [("trio/simulator", True, False)]


def test_13_a_private_repository_needs_an_installation_and_a_strategy_that_can_read_it(
    local_client, use_registry, spy, clock
):
    use_registry(WITH_SECOND_STRATEGY)
    link = "https://github.com/example-dev/TandemKit/pull/1"
    gateway = spy.inner
    # not installed: a pasted link is unreadable, and the list does not name it
    assert "osaid-review cannot read this repository." in body(
        post(local_client, "/mine/", link=link)
    )
    assert "example-dev/TandemKit" not in page(local_client, "/mine/")
    # installed (the fixture's way of saying so), and the person asks again
    gateway._repos["example-dev/tandemkit"].installed = True
    gateway.pulls.append(
        type(gateway.pulls[0])(
            **{
                **gateway.get_pull("jwoglom/TandemKit", 9004).__dict__,
                "repo": "example-dev/TandemKit",
                "number": 1,
            }
        )
    )
    clock.advance(61)  # an unreadable answer is checked again soon
    html = page(local_client, "/mine/")  # the forks, refreshed
    assert "osaid-review cannot read this repository." not in html
    opened = post(local_client, "/mine/", link=link)
    assert opened.status_code == 302 and opened["Location"] == "/pr/example-dev/TandemKit/1/"
    html = page(local_client, opened["Location"])
    # readable now, but a strategy only tests a private repository its machines can read: the
    # fork is not on any strategy's list
    assert radios(html) == [("trio/simulator", False, True), ("loop/check", False, True)]
    for label in ("Simulator test", "Build check"):
        assert f"The {label} cannot read this private repository, so it cannot test it yet." in html
    # the original, which the first strategy lists, is testable with it and not with the other
    original = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert radios(original) == [
        ("trio/simulator", True, False),
        ("loop/check", False, True),
    ]
    assert "The Simulator test cannot read" not in original
    assert "The Build check cannot read this private repository" in original
