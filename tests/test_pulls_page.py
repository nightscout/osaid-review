"""One pull request: /pr/<owner>/<repo>/<number>/."""

import re

import pytest

from github.fixtures import simulate_outage
from pulls.models import PullRequest
from tests.pulls_helpers import (
    WITH_ALL_STRATEGIES,
    WITH_SECOND_STRATEGY,
    Spy,
    body,
    gateway_from,
    shipped_data,
    switch,
)


@pytest.fixture
def spy(use_gateway):
    data = shipped_data()
    data["pulls"] += [
        {
            "repo": "nightscout/nocturne",
            "number": 9101,
            "title": "<script>alert('title')</script>",
            "body": "<script>alert('body')</script>\n<img src=x onerror=alert(1)>\n"
            "[a link](https://example.org/x) **not bold** `code` &amp; <b>raw</b>",
            "author": "<i>author</i>",
            "head_ref": "<b>branch</b>",
            "labels": ["<u>x</u>"],
        },
        {"repo": "nightscout/nocturne", "number": 9102, "title": "No description", "author": "x"},
    ]
    return use_gateway(Spy(gateway_from(data)))


def page(client, path, status=200):
    response = client.get(path)
    assert response.status_code == status, path
    return body(response)


def options(html):
    """(radio value, checked, disabled) of each strategy option, in order."""
    return [
        (m.group(1), " checked" in m.group(2), " disabled" in m.group(2))
        for m in re.finditer(r'<input type="radio" name="strategy" value="([^"]*)"([^>]*)>', html)
    ]


def option_text(html, value):
    start = html.index(">", html.index(f'value="{value}"')) + 1
    return re.sub(
        r"\s+", " ", re.sub(r"<[^>]+>", " ", html[start : html.index("</label>", start)])
    ).strip()


def test_the_facts_of_a_pull_request(local_client, spy):
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert "<h1" in html and "Settings screen: show time of last pump contact" in html
    assert '<span class="muted mono">#9004</span>' in html
    assert '<span class="mono">jwoglom/TandemKit</span>' in html
    assert '<span class="tag">Trio</span>' in html and '<span class="tag">Loop</span>' in html
    assert "by example-dev" in html
    assert "last-contact-row → main" in html
    sha = spy.inner.get_pull("jwoglom/TandemKit", 9004).head_sha
    assert f'head <span class="mono">{sha[:7]}</span>' in html and sha not in html
    assert (
        '<a href="https://github.com/jwoglom/TandemKit/pull/9004" target="_blank" '
        'rel="noopener noreferrer">Open on GitHub ↗</a>'
    ) in html
    assert 'href="/p/trio/"' in html  # back to where it was opened from
    assert 'id="test"' in html and '<div id="strategy-form"></div>' in html
    assert "Tests of this pull request" in html


def test_a_fork_and_a_first_time_contributor_are_tagged(local_client, spy):
    html = page(local_client, "/pr/nightscout/Trio/9002/")
    assert '<span class="tag alert">Fork</span>' in html
    assert '<span class="tag alert">First-time contributor</span>' in html
    assert '<span class="tag">Draft</span>' not in html
    assert '<span class="tag">Draft</span>' in page(local_client, "/pr/nightscout/Trio/9003/")


def test_the_description_is_plain_escaped_preformatted_text(local_client, spy):
    html = page(local_client, "/pr/nightscout/nocturne/9101/")
    assert "<script>alert" not in html and "<img src=x" not in html and "<b>raw</b>" not in html
    assert "<i>author</i>" not in html and "<b>branch</b>" not in html and "<u>x</u>" not in html
    assert "&lt;script&gt;alert(&#x27;title&#x27;)&lt;/script&gt;" in html  # the title
    block = html.split('<div class="pre">')[1].split("</div>")[0]
    assert "&lt;script&gt;alert(&#x27;body&#x27;)&lt;/script&gt;" in block
    assert "&lt;img src=x onerror=alert(1)&gt;" in block
    assert (
        "[a link](https://example.org/x) **not bold** `code` &amp;amp; &lt;b&gt;raw&lt;/b&gt;"
        in block
    )
    assert "<a " not in block and "<strong" not in block and "<code" not in block
    assert "This pull request has no description." in page(
        local_client, "/pr/nightscout/nocturne/9102/"
    )


def test_a_pull_request_in_a_repository_of_no_project_is_not_found(local_client, spy):
    assert local_client.get("/pr/example-org/sample-chart-lib/1/").status_code == 404
    assert local_client.get("/pr/nobody/nothing/1/").status_code == 404
    assert local_client.get("/pr/example-dev/TandemKit/1/").status_code == 404  # unreadable
    assert local_client.get("/pr/nightscout/Trio/424242/").status_code == 404  # no such number
    # a fork of a project's repository belongs to it only where the project takes forks
    assert local_client.get("/pr/example-dev/Trio/12/").status_code == 404


def test_the_pull_request_is_fetched_once_and_saved_then_read_again_when_old(
    local_client, spy, clock
):
    assert not PullRequest.objects.exists()
    page(local_client, "/pr/nightscout/nocturne/9020/")
    assert spy.count("get_pull") == 1
    assert PullRequest.objects.get().number == 9020
    page(local_client, "/pr/nightscout/nocturne/9020/")
    assert spy.count("get_pull") == 1
    clock.advance(181)
    page(local_client, "/pr/nightscout/nocturne/9020/")
    assert spy.count("get_pull") == 2
    # with GitHub gone the saved copy is shown
    clock.advance(1000)
    local_client.get("/strategies/")
    simulate_outage(True)
    assert "Reports page: keep the date range" in page(
        local_client, "/pr/nightscout/nocturne/9020/"
    )


def test_nothing_saved_and_github_down_is_a_503_not_a_crash(local_client, spy):
    local_client.get("/strategies/")
    simulate_outage(True)
    html = page(local_client, "/pr/nightscout/nocturne/9020/", status=503)
    assert "GitHub could not be reached just now" in html


def test_a_closed_pull_request_keeps_its_page_and_loses_the_picker(local_client, spy, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    html = page(local_client, "/pr/nightscout/Trio/8990/?project=trio")
    assert "This pull request is closed. Its earlier tests are below." in html
    assert '<span class="tag">Merged</span>' in html
    assert 'type="radio"' not in html and "Run a test" in html
    assert "Tests of this pull request" in html
    assert "No test is set up for this repository yet" not in html


# ---------------------------------------------------------------- the picker


def test_one_option_per_strategy_across_projects_with_the_access_line(
    local_client, spy, use_registry
):
    use_registry(WITH_SECOND_STRATEGY)
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert options(html) == [("trio/simulator", True, False), ("loop/check", False, True)]
    first = option_text(html, "trio/simulator")
    assert first.startswith("Trio · Simulator test Builds the pull request, installs it")
    assert (
        "Self-hosted macOS workers, through jwoglom/trio-test-harness · usually 30 to 90 minutes "
        "· 0 of 2 slots in use"
    ) in first
    assert first.endswith("You can start this: you are in nightscout/trio-codeowners")
    second = option_text(html, "loop/check")
    assert second.startswith("Loop · Build check Builds the pull request and starts it.")
    assert "Some machines · usually 5 to 10 minutes · 0 of 3 slots in use" in second
    assert "View only. Starting Loop tests needs write access to LoopKit/LoopWorkspace." in second
    assert 'role="radiogroup"' in html


def test_the_context_project_is_listed_first_and_its_first_startable_option_selected(
    local_client, spy, use_registry
):
    use_registry(WITH_SECOND_STRATEGY)
    switch(local_client, "another-example")  # can start Loop, not Trio
    html = page(local_client, "/pr/loopandlearn/OmnipodKit/9005/?project=loop")
    assert options(html) == [("loop/check", True, False), ("trio/simulator", False, True)]
    assert "View only. Starting Trio tests needs membership of the team" in option_text(
        html, "trio/simulator"
    )
    # opened from the project that cannot start anything: the first option that can
    html = page(local_client, "/pr/loopandlearn/OmnipodKit/9005/?project=trio")
    assert options(html) == [("trio/simulator", False, True), ("loop/check", True, False)]
    # no context, or one that is not a project of the repository: registry order
    for query in ("", "?project=nocturne", "?project=nothing"):
        html = page(local_client, f"/pr/loopandlearn/OmnipodKit/9005/{query}")
        assert [o[0] for o in options(html)] == ["trio/simulator", "loop/check"]


def test_a_project_with_no_strategy_gets_a_dashed_line_that_cannot_be_chosen(local_client, spy):
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert options(html) == [("trio/simulator", True, False)]
    dashed = html.split('<div class="opt off">')[1].split("</fieldset>")[0]
    assert "No test is set up for Loop yet." in dashed and "<input" not in dashed


def test_no_strategy_at_all_replaces_the_picker_with_one_sentence(local_client, spy):
    html = page(local_client, "/pr/LoopKit/Loop/9010/?project=loop")
    assert "No test is set up for this repository yet." in html
    assert '<a href="/strategies/">See Test strategies</a>' in html
    assert 'type="radio"' not in html and "strategy-form" not in html
    assert "No test is set up for Loop yet." not in html  # one sentence, not two
    assert "No test is set up for this repository yet." in page(
        local_client, "/pr/nightscout/nocturne/9020/"
    )


def test_a_strategy_that_does_not_apply_to_the_repositorys_role_is_not_offered(
    local_client, spy, use_registry
):
    use_registry(
        WITH_SECOND_STRATEGY
        + """
[projects.loop.strategies.rootonly]
label = "Root only"
summary = "Only the main repository."
runs_on = "Elsewhere"
typical_minutes = [1, 2]
max_active = 1
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
only_roles = ["root"]
"""
    )
    on_other = page(local_client, "/pr/jwoglom/TandemKit/9004/")
    assert [o[0] for o in options(on_other)] == ["trio/simulator", "loop/check"]
    # a pull request in the project's root offers it
    from github import PullInfo

    # the fixtures have no pull request in the project's root: make one

    base = spy.inner.get_pull("LoopKit/Loop", 9010)
    spy.inner.pulls.append(
        PullInfo(**{**base.__dict__, "repo": "LoopKit/LoopWorkspace", "number": 5})
    )
    on_root = page(local_client, "/pr/LoopKit/LoopWorkspace/5/?project=loop")
    assert [o[0] for o in options(on_root)] == ["loop/check", "loop/rootonly"]


def test_owning_a_fork_does_not_count(local_client, spy, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = page(local_client, "/pr/example-dev/nocturne/3/?project=nocturne")
    assert options(html) == [("nocturne/check", False, True)]
    text = option_text(html, "nocturne/check")
    assert (
        "View only. Starting Nocturne tests needs write access to nightscout/nocturne. "
        "Owning this fork does not count."
    ) in text
    assert '<span class="tag">fork of nightscout/nocturne</span>' in html
    # the same pull request seen by someone who is not its owner: no sentence about owning
    switch(local_client, "another-example")
    text = option_text(page(local_client, "/pr/example-dev/nocturne/3/"), "nocturne/check")
    assert "Owning this fork does not count." not in text
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in text
    # the owner of a fork of a project they may test in is let through, on the original's rule
    switch(local_client, "example-dev")
    html = page(local_client, "/pr/example-dev/Trio/12/?project=trio")
    assert options(html) == [("trio/simulator", True, False)]
    assert "You can start this: you are in nightscout/trio-codeowners" in html
    assert "Owning this fork" not in html


def test_a_private_repository_a_strategy_cannot_read_is_disabled_with_the_reason(
    local_client, spy, use_registry
):
    use_registry(WITH_SECOND_STRATEGY)
    # jwoglom/TandemKit is private: the first strategy lists it in can_read_private, the second not
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert options(html) == [("trio/simulator", True, False), ("loop/check", False, True)]
    assert "cannot read this private repository" not in option_text(html, "trio/simulator")
    assert (
        "The Build check cannot read this private repository, so it cannot test it yet. "
        "Ask the people who run that strategy to give its machines access."
    ) in option_text(html, "loop/check")
    # a private fork is another repository: the list names the original only
    html = page(local_client, "/pr/sample-contributor/TandemKit/7/?project=trio")
    assert [o[1:] for o in options(html)] == [(False, True), (False, True)]
    assert (
        "The Simulator test cannot read this private repository, so it cannot test it yet."
        in option_text(html, "trio/simulator")
    )
    assert "You can start this" in option_text(html, "trio/simulator")  # and says it is not that
    assert 'type="radio"' in html and "checked" not in html


def test_the_access_line_is_decided_on_the_projects_repository_not_the_pull_requests(
    local_client, spy, use_registry
):
    """Plan 8, 12: the owner of a fork who has no access to the original is refused."""
    use_registry(WITH_ALL_STRATEGIES)
    html = page(local_client, "/pr/example-dev/nocturne/3/")
    assert options(html)[0][1:] == (
        False,
        True,
    )  # example-dev owns it and has only read on the original
    assert "Owning this fork does not count." in html
