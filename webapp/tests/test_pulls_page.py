"""One pull request: /pr/<owner>/<repo>/<number>/."""

import pytest

from github.fixtures import simulate_outage
from pulls.models import PullRequest
from tests.pulls_helpers import (
    NO_LOOP_TEST,
    PRIVATE_WITH_SECOND_STRATEGY,
    WITH_ALL_STRATEGIES,
    WITH_SECOND_STRATEGY,
    Spy,
    body,
    discover,
    form_card,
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
    spy = use_gateway(Spy(gateway_from(data)))
    discover()  # housekeeping, as before any page in a deployment
    spy.calls.clear()
    return spy


def page(client, path, status=200):
    response = client.get(path)
    assert response.status_code == status, path
    return body(response)


def state_label(html: str) -> str:
    """The heading's one state label ("open", "draft", "merged" or "closed"), which comes before
    the title."""
    head = html.split('class="m-h1 pr-pin-title"')[0]
    assert head.count('class="pr-state ') == 1
    state = head.split('class="pr-state pr-state-')[1].split('"')[0]
    assert head.endswith(f"{state.capitalize()}</span>\n      <h1 ")
    return state


def manual(pull: str, project: str = "trio", strategy: str = "simulator") -> str:
    """The address of a strategy's form on pull request "owner/repo/number"."""
    return f"/pr/{pull}/testing/new/?project={project}&strategy={strategy}"


def test_the_facts_of_a_pull_request(local_client, spy):
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    assert "<h1" in html and "Settings screen: show time of last pump contact" in html
    assert '<span class="muted mono">#9004</span>' in html
    assert (
        '<span class="mono"><span title="jwoglom/TandemKit">jwoglom/TandemKit</span></span>' in html
    )
    assert "<span>Trio, Loop</span>" in html
    assert "by example-dev" in html
    assert '<span class="mono">last-contact-row</span>→<span class="mono">main</span>' in html
    sha = spy.inner.get_pull("jwoglom/TandemKit", 9004).head_sha
    assert (
        f'head <a class="sha mono" href="/pr/jwoglom/TandemKit/9004/commits/{sha}/?project=trio"'
        f' title="{sha}">{sha[:7]}</a>'
    ) in html
    assert 'href="https://github.com/jwoglom/TandemKit/pull/9004"' in html
    assert "Open on GitHub ↗" in html
    assert 'href="/p/trio/"' in html  # back to where it was opened from
    # starting a test lives on its own tab
    assert '<div id="strategy-form">' not in html and 'type="radio"' not in html


def test_every_tab_is_in_the_heading_and_keeps_the_project_it_was_opened_from(local_client, spy):
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/?project=trio")
    nav = html.split('<nav class="pr-tabs"')[1].split("</nav>")[0]
    for suffix, label in (
        ("", "Overview"),
        ("commits/", "Commits"),
        ("files/", "Files changed"),
        ("checks/", "CI checks"),
        ("review/", "Agentic review"),
        ("testing/", "Agentic tests"),
    ):
        assert f'href="/pr/jwoglom/TandemKit/9004/{suffix}?project=trio"' in nav
        assert label in nav
    assert 'aria-current="page"' in nav.split("Overview")[0]
    # GitHub's three, the divider, then the results, in that order
    order = [
        nav.index(word)
        for word in ("Files changed", "tab-sep", "CI checks", "Agentic review", "Agentic tests")
    ]
    assert order == sorted(order)


def test_a_first_time_contributor_is_tagged_and_a_fork_is_not(local_client, spy):
    html = page(local_client, "/pr/nightscout/Trio/9002/")  # from a fork: most are
    assert ">Fork</span>" not in html
    assert '<span class="tag alert">First-time contributor</span>' in html
    assert state_label(html) == "open"
    assert state_label(page(local_client, "/pr/nightscout/Trio/9003/")) == "draft"


def test_a_pull_request_in_a_repository_of_no_project_is_not_found(local_client, spy):
    assert local_client.get("/pr/example-org/sample-chart-lib/1/").status_code == 404
    assert local_client.get("/pr/nobody/nothing/1/").status_code == 404
    assert local_client.get("/pr/example-dev/private-kit/1/").status_code == 404  # unreadable
    assert local_client.get("/pr/nightscout/Trio/424242/").status_code == 404  # no such number
    # a fork of a project's repository belongs to it only where the project takes forks; one in
    # a project that takes none opens only when its owner can use osaid-review, as example-dev
    # can (test_fork_by_address)
    assert local_client.get("/pr/example-dev/Trio/12/").status_code == 200


def test_the_pull_request_is_fetched_once_and_saved_then_read_again_when_old(
    local_client, spy, clock
):
    """(How many reads that takes is in test_pulls_reads.py: offline mode keeps no copy of
    GitHub's answers between reads, so it reads the invented GitHub freely.)"""
    assert not PullRequest.objects.exists()
    page(local_client, "/pr/nightscout/nocturne/9020/")
    saved = PullRequest.objects.get()
    assert saved.number == 9020 and saved.seen_at == clock.current
    clock.advance(60)
    page(local_client, "/pr/nightscout/nocturne/9020/")
    assert PullRequest.objects.get().seen_at == saved.seen_at  # fresh: not saved again
    clock.advance(121)
    page(local_client, "/pr/nightscout/nocturne/9020/")
    assert PullRequest.objects.get().seen_at == clock.current  # old: read again and saved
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
    html = page(local_client, "/pr/nightscout/Trio/8990/testing/?project=trio")
    assert "This pull request is closed." in html
    assert state_label(html) == "merged"
    assert listed_tests(html) == [] and "Run a test" in html
    assert ">Manual</a>" not in html and "Autofill" not in html
    assert "Tests of this pull request" in html
    assert "No test is set up for this repository yet" not in html


# ---------------------------------------------------------------- the tests to run


def test_one_entry_per_strategy_across_projects_with_the_access_line(
    local_client, spy, use_registry
):
    use_registry(WITH_SECOND_STRATEGY)
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/testing/?project=trio")
    # Trio's has autofill set up; the second strategy has not, and example-dev cannot start it
    assert listed_tests(html) == [("trio/simulator", True, True), ("loop/check", False, False)]
    first = words_of(html, "trio/simulator")
    assert first.startswith("Trio · Simulator test Builds the pull request, installs it")
    # more than one way to run it (a run on this computer is off in tests): named here, and
    # each one's details are on its form
    assert "Run with GitHub Actions or Command to copy" in first
    assert "slots in use" not in html
    assert "You can start this: you are in nightscout/trio-codeowners" in first
    assert first.endswith("Autofill Manual")
    second = words_of(html, "loop/check")
    assert second.startswith("Loop · Build check Builds the pull request and starts it.")
    assert "Some machines · usually 5 to 10 minutes View only." in second
    assert "View only. Starting Loop tests needs write access to LoopKit/LoopWorkspace." in second
    assert '<li class="run-card off" id="s-loop-check"' in html
    # Manual is the strategy's own page; Autofill a POST with its CSRF token
    assert (
        'href="/pr/jwoglom/TandemKit/9004/testing/new/?project=trio&amp;strategy=simulator"' in html
    )
    form = html.split('action="/pr/jwoglom/TandemKit/9004/testing/autofill/"')[1].split("</form>")[
        0
    ]
    assert 'name="csrfmiddlewaretoken"' in form
    assert 'name="project" value="trio"' in form and 'name="strategy" value="simulator"' in form
    assert '<use href="#i-sparkle"/>' in form and 'id="i-sparkle"' in html


def test_the_context_project_is_listed_first(local_client, spy, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    switch(local_client, "another-example")  # can start Loop, not Trio
    html = page(local_client, "/pr/loopandlearn/OmnipodKit/9005/testing/?project=loop")
    # Trio's test stays open to them for its command, which needs no access to start tests,
    # but they cannot autofill it
    assert listed_tests(html) == [("loop/check", True, False), ("trio/simulator", True, False)]
    text = words_of(html, "trio/simulator")
    assert "View only. Starting Trio tests needs membership of the team" in text
    assert "You can still copy the command and run it yourself." in text
    html = page(local_client, "/pr/loopandlearn/OmnipodKit/9005/testing/?project=trio")
    assert [t[0] for t in listed_tests(html)] == ["trio/simulator", "loop/check"]
    # no context, or one that is not a project of the repository: registry order
    for query in ("", "?project=nocturne", "?project=nothing"):
        html = page(local_client, f"/pr/loopandlearn/OmnipodKit/9005/testing/{query}")
        assert [t[0] for t in listed_tests(html)] == ["trio/simulator", "loop/check"]


def test_a_project_with_no_strategy_is_a_line_of_its_own(local_client, spy):
    html = page(local_client, "/pr/jwoglom/TandemKit/9004/testing/?project=trio")
    assert listed_tests(html) == [("trio/simulator", True, True)]
    assert "No test is set up for Loop yet." in html
    assert "strategy-form" not in html  # the form is on the strategy's own page


def test_no_strategy_at_all_replaces_the_list_with_one_sentence(local_client, spy):
    html = page(local_client, "/pr/LoopKit/Loop/9010/testing/?project=loop")
    assert "No test is set up for this repository yet." in html
    assert '<a href="/strategies/">See Test strategies</a>' in html
    assert listed_tests(html) == [] and "strategy-form" not in html
    assert "No test is set up for Loop yet." not in html  # one sentence, not two
    # Nocturne's repository has its browser test
    nocturne = page(local_client, "/pr/nightscout/nocturne/9020/testing/")
    assert "No test is set up for this repository yet." not in nocturne
    assert [name for name, _, _ in listed_tests(nocturne)] == ["nocturne/browser"]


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
max_per_user = 1
driver = "fake"
result = "osaid_review_result"
only_roles = ["root"]
"""
    )
    on_other = page(local_client, "/pr/jwoglom/TandemKit/9004/testing/")
    assert [t[0] for t in listed_tests(on_other)] == ["trio/simulator", "loop/check"]
    # a pull request in the project's root offers it
    from github import PullInfo

    # the fixtures have no pull request in the project's root: make one

    base = spy.inner.get_pull("LoopKit/Loop", 9010)
    spy.inner.pulls.append(
        PullInfo(**{**base.__dict__, "repo": "LoopKit/LoopWorkspace", "number": 5})
    )
    on_root = page(local_client, "/pr/LoopKit/LoopWorkspace/5/testing/?project=loop")
    assert [t[0] for t in listed_tests(on_root)] == ["loop/check", "loop/rootonly"]


def test_owning_a_fork_does_not_count(local_client, spy, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = page(local_client, "/pr/example-dev/nocturne/3/testing/?project=nocturne")
    assert listed_tests(html) == [
        ("nocturne/browser", True, False),
        ("nocturne/check", False, False),
    ]
    text = words_of(html, "nocturne/check")
    assert (
        "View only. Starting Nocturne tests needs write access to nightscout/nocturne. "
        "Owning this fork does not count."
    ) in text
    assert (
        '<span class="tag"><span title="example-dev/nocturne">example-dev&#x27;s fork</span></span>'
        in html
    )
    # the same pull request seen by someone who is not its owner: no sentence about owning
    switch(local_client, "another-example")
    text = words_of(page(local_client, "/pr/example-dev/nocturne/3/testing/"), "nocturne/check")
    assert "Owning this fork does not count." not in text
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in text
    # the owner of a fork of a project they may test in is let through, on the original's rule
    switch(local_client, "example-dev")
    html = page(local_client, "/pr/example-dev/Trio/12/testing/?project=trio")
    assert listed_tests(html) == [("trio/simulator", True, True)]
    assert "You can start this: you are in nightscout/trio-codeowners" in html
    assert "Owning this fork" not in html


def test_a_private_repository_a_strategy_cannot_read_is_disabled_with_the_reason(
    local_client, spy, use_registry
):
    use_registry(PRIVATE_WITH_SECOND_STRATEGY)
    # example-org/private-kit is private: only the first strategy lists it in can_read_private
    html = page(local_client, "/pr/example-org/private-kit/3/testing/?project=trio")
    assert listed_tests(html) == [("trio/simulator", True, True), ("loop/check", False, False)]
    assert "cannot read this private repository" not in words_of(html, "trio/simulator")
    assert (
        "The Build check cannot read this private repository, so it cannot test it yet. "
        "Ask the people who run this test to give its machines access."
    ) in words_of(html, "loop/check")
    # a private fork is another repository: the list names the original only. GitHub Actions
    # cannot test it; the command, run with the person's own access, still can, and no agent
    # reads it for a test nobody can start
    html = page(local_client, "/pr/sample-contributor/private-kit/7/testing/?project=trio")
    assert listed_tests(html) == [("trio/simulator", True, False), ("loop/check", False, False)]
    text = words_of(html, "trio/simulator")
    assert "GitHub Actions cannot read this private repository, so it cannot test it yet." in text
    assert "You can start this" in text  # and says it is not that
    form = form_card(page(local_client, manual("sample-contributor/private-kit/7")))
    assert 'name="runner" value="command"' in form and 'value="actions"' not in form


def test_the_access_line_is_decided_on_the_projects_repository_not_the_pull_requests(
    local_client, spy, use_registry
):
    """Plan 8, 12: the owner of a fork who has no access to the original is refused."""
    use_registry(WITH_ALL_STRATEGIES)
    html = page(local_client, "/pr/example-dev/nocturne/3/testing/")
    # example-dev owns it and has only read on the original
    assert ("nocturne/check", False, False) in listed_tests(html)
    assert "Owning this fork does not count." in html
