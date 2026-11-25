"""The pull request lists: / and /p/<project>/."""

import re

import pytest

from github.fixtures import simulate_outage
from pulls.models import PullRequest, RepoSync
from tests.pulls_helpers import (
    SHIPPED_CONFIG,
    WITH_ALL_STRATEGIES,
    Spy,
    body,
    gateway_from,
    post,
    shipped_data,
    switch,
)


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(shipped_data())))


def page(client, path="/"):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


def at(html, text):
    assert text in html, text
    return html.index(text)


def row(html, number):
    """The markup of one pull request's row."""
    start = html.index(f'<span class="muted mono">#{number}</span>')
    ends = [html.find(marker, start) for marker in ('<div class="pr">', "</section>", "<details")]
    return html[html.rindex('<div class="pr">', 0, start) : min(e for e in ends if e != -1)]


def test_the_list_groups_by_project_then_repository_root_first(local_client, spy):
    html = page(local_client)
    trio, loop, nocturne = (at(html, f">{n}</h2>") for n in ("Trio", "Loop", "Nocturne"))
    assert trio < loop < nocturne
    # in a project: the root first, then the others by name
    root = at(html, ">nightscout/Trio</h3>")
    kit = at(html, ">jwoglom/TandemKit</h3>")
    assert trio < root < kit < loop
    assert at(html, ">LoopKit/Loop</h3>") > loop
    assert at(html, ">nightscout/nocturne</h3>") > nocturne
    assert "3 open" in html and "1 open" in html
    assert 'aria-current="page">All projects</a>' in html
    # a repository of no project, and every fork, stay out
    assert "example-dev/Trio" not in html and "example-org" not in html


def test_a_repository_in_two_projects_is_under_both_and_tagged_with_the_other(local_client, spy):
    html = page(local_client)
    assert html.count(">jwoglom/TandemKit</h3>") == 2
    assert html.count("Settings screen: show time of last pump contact") == 2
    trio_part, loop_part = html.split('id="group-loop"')
    assert '<span class="tag">also in Loop</span>' in trio_part
    assert '<span class="tag">also in Trio</span>' in loop_part
    assert "also in" not in trio_part.replace("also in Loop", "")


def test_a_project_page_lists_only_that_project_and_unknown_ones_are_404(local_client, spy):
    html = page(local_client, "/p/loop/")
    assert 'href="/p/loop/" class="here" aria-current="page"' in html
    assert "LoopKit/Loop</h3>" in html and "nightscout/Trio" not in html
    assert '<span class="tag">also in Trio</span>' in html  # still said when only Loop is shown
    assert local_client.get("/p/nothing/").status_code == 404
    assert local_client.get("/p/Trio/").status_code == 404


def test_each_row_has_its_tags_number_author_and_age(local_client, spy):
    html = page(local_client)
    first = row(html, 9001)
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in first
    assert "Show override name on the Live Activity" in first
    assert "example-dev" in first and re.search(r"updated [23] hours ago", first)
    assert "Fork" not in first and "Draft" not in first and "First-time" not in first
    second = row(html, 9002)
    assert '<span class="tag alert">Fork</span>' in second
    assert '<span class="tag alert">First-time contributor</span>' in second
    assert "updated 1 day ago" in second
    assert '<span class="tag">Draft</span>' in row(html, 9003)
    assert "Not tested" in first  # milestone 5 fills this slot in


def test_titles_and_names_from_outside_are_escaped(local_client, use_gateway):
    data = shipped_data()
    data["pulls"].append(
        {
            "repo": "nightscout/nocturne",
            "number": 9100,
            "title": "<script>alert('t')</script>",
            "author": "<img src=x onerror=alert(1)>",
        }
    )
    use_gateway(gateway_from(data))
    html = page(local_client)
    assert "<script>alert" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(&#x27;t&#x27;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_test_view_only_and_no_test_set_up_depend_on_the_person(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    # can start Trio (team) and nothing else
    html = page(local_client)
    trio = row(html.split('id="group-trio"')[1].split('id="group-loop"')[0], 9001)
    assert 'href="/pr/nightscout/Trio/9001/?project=trio#test">Test</a>' in trio
    loop_part = html.split('id="group-loop"')[1].split('id="group-nocturne"')[0]
    assert "View only" in row(loop_part, 9010)
    assert 'title="Starting Loop tests needs write access to LoopKit/LoopWorkspace."' in row(
        loop_part, 9010
    )
    nocturne_part = html.split('id="group-nocturne"')[1]
    assert "View only" in row(nocturne_part, 9020)
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in nocturne_part

    # can start Loop only
    switch(local_client, "another-example")
    html = page(local_client)
    trio_part = html.split('id="group-trio"')[1].split('id="group-loop"')[0]
    assert "View only" in row(trio_part, 9001)
    assert (
        "Starting Trio tests needs membership of the team nightscout/trio-codeowners." in trio_part
    )
    loop_part = html.split('id="group-loop"')[1].split('id="group-nocturne"')[0]
    assert 'href="/pr/LoopKit/Loop/9010/?project=loop#test">Test</a>' in row(loop_part, 9010)
    # the shared repository: each project's own answer on its own copy of the row
    assert "View only" in row(trio_part, 9004)
    assert "#test" in row(loop_part, 9004)

    # can start Trio and Nocturne
    switch(local_client, "sample-contributor")
    html = page(local_client)
    # Trio's three, TandemKit and OmnipodKit in Trio, and Nocturne's
    assert html.count(">Test</a>") == 3 + 1 + 1 + 1


def test_a_project_with_no_strategy_says_so_on_every_row(local_client, spy):
    html = page(local_client)
    loop_part = html.split('id="group-loop"')[1].split('id="group-nocturne"')[0]
    assert '<span class="tag">No test set up yet</span>' in loop_part
    # LoopKit/Loop #9010, TandemKit #9004, OmnipodKit #9005
    assert loop_part.count("No test set up</span>") == 3
    assert "Test</a>" not in loop_part and "View only" not in loop_part
    trio_part = html.split('id="group-trio"')[1].split('id="group-loop"')[0]
    assert '<span class="tag">Simulator test</span>' in trio_part
    assert "No test set up" not in trio_part


def test_repositories_with_nothing_open_collapse(local_client, spy):
    html = page(local_client)
    assert "15 other Trio repositories have no open pull requests." in html
    assert "<details" in html and "Show them" in html
    assert '<li class="mono">loopandlearn/OmnipodKit</li>' not in html  # it has one open
    assert '<li class="mono">loopandlearn/DanaKit</li>' in html
    assert "11 other Loop repositories have no open pull requests." in html
    nocturne = page(local_client, "/p/nocturne/")
    assert "have no open pull requests" not in nocturne
    # one project with only quiet repositories
    only_quiet = page(local_client, "/p/nocturne/?repo=nightscout/nocturne&hide_drafts=1")
    assert "#9020" in only_quiet


def test_trio_includes_a_repository_with_a_pull_request_found_by_discovery(local_client, spy):
    html = page(local_client, "/p/trio/")
    assert ">loopandlearn/OmnipodKit</h3>" in html
    assert "Pod status wording" in html
    assert "loopandlearn/OmnipodKit</h3>" in page(local_client, "/p/loop/")  # Loop lists it too


def test_filters_narrow_the_list_and_live_in_the_address(local_client, spy):
    by_repo = page(local_client, "/?repo=jwoglom/TandemKit")
    assert "#9004" in by_repo and "#9001" not in by_repo and "#9010" not in by_repo
    assert '<option value="jwoglom/TandemKit" selected>' in by_repo
    assert "Trio</h2>" in by_repo and "Loop</h2>" in by_repo and "Nocturne</h2>" not in by_repo

    by_author = page(local_client, "/?author=sample-contributor")
    assert "#9002" in by_author and "#9020" in by_author and "#9001" not in by_author
    assert '<option value="sample-contributor" selected>' in by_author
    # the signed-in person comes first in the list of authors
    options = re.findall(r'<option value="([^"]*)"[^>]*>', by_author.split('id="f-author"')[1])
    assert options[:3] == ["", "example-dev", "another-example"]

    no_drafts = page(local_client, "/?hide_drafts=1")
    assert "#9003" not in no_drafts and "#9001" in no_drafts
    assert 'name="hide_drafts" value="1" checked' in no_drafts
    both = page(local_client, "/p/trio/?author=example-dev&hide_drafts=1")
    assert "#9001" in both and "#9002" not in both and "#9003" not in both
    ignored = page(local_client, "/?repo=nobody/nothing&author=nobody")
    assert "No open pull requests match." in ignored


def test_nothing_matching_the_filters_says_so_and_offers_to_clear_them(local_client, spy):
    html = page(local_client, "/p/nocturne/?author=another-example")
    assert "No open pull requests match." in html
    assert '<a href="/p/nocturne/">Clear filters</a>' in html
    assert "<h3" not in html
    assert "No open pull requests match." not in page(local_client, "/p/nocturne/")


def test_the_page_reads_only_the_repositories_it_shows_and_only_when_stale(
    local_client, spy, clock
):
    page(local_client, "/p/nocturne/")
    assert [c[1] for c in spy.calls if c[0] == "list_open_pulls"] == ["nightscout/nocturne"]
    spy.reset()
    page(local_client, "/?repo=nightscout/Trio")
    assert [c[1] for c in spy.calls if c[0] == "list_open_pulls"] == ["nightscout/Trio"]
    spy.reset()

    clock.advance(179)
    page(local_client, "/?repo=nightscout/Trio")
    assert spy.count("list_open_pulls") == 0
    clock.advance(2)
    page(local_client, "/?repo=nightscout/Trio")
    assert spy.count("list_open_pulls") == 1
    # a whole-list view reads every repository once, in parallel, the ones just read excepted
    spy.reset()
    page(local_client)
    assert spy.count("list_open_pulls") == 30
    assert "nightscout/nocturne" in {c[1] for c in spy.calls if c[0] == "list_open_pulls"}


def test_the_age_of_the_list_is_shown(local_client, spy, clock):
    assert "Updated just now · " in page(local_client)
    clock.advance(150)
    assert "Updated 2 minutes ago · " in page(local_client)
    clock.advance(100)  # now older than three minutes: read again
    assert "Updated just now · " in page(local_client)


def test_refresh_reads_again_now_and_returns_to_the_same_view(local_client, spy):
    page(local_client, "/p/trio/?author=example-dev")
    spy.reset()
    response = post(local_client, "/p/trio/?author=example-dev&hide_drafts=1")
    assert response.status_code == 302
    assert response["Location"] == "/p/trio/?author=example-dev&hide_drafts=1"
    assert spy.count("list_open_pulls") == 18  # every Trio repository, however fresh
    assert "Refresh</button>" in page(local_client, "/p/trio/")


def test_refresh_needs_the_csrf_token(local_client, spy):
    local_client.get("/")
    assert local_client.post("/").status_code == 403


def test_a_github_outage_shows_the_saved_list_and_says_when_it_is_from(local_client, spy, clock):
    page(local_client)
    saved = RepoSync.objects.get(repo="nightscout/Trio").fetched_at
    clock.advance(400)
    simulate_outage(True)
    html = page(local_client, "/p/trio/")
    assert (
        f"Showing the list as of {saved.strftime('%H:%M')}. GitHub could not be reached just now."
    ) in html
    assert "Show override name on the Live Activity" in html  # the saved data
    assert PullRequest.objects.filter(repo="nightscout/Trio", state="open").count() == 3
    simulate_outage(False)
    assert "GitHub could not be reached" not in page(local_client, "/p/trio/")


def test_a_first_read_during_an_outage_is_an_empty_list_with_a_notice(local_client, spy):
    local_client.get("/strategies/")  # the person's access is known before GitHub goes away
    simulate_outage(True)
    html = page(local_client, "/p/nocturne/")
    assert "GitHub could not be reached just now." in html
    assert "#9020" not in html


def test_a_closed_pull_request_leaves_the_list_but_stays_saved(local_client, spy, clock):
    page(local_client, "/p/nocturne/")
    spy.inner.pulls = [p for p in spy.inner.pulls if p.number != 9020]
    clock.advance(400)
    assert "#9020" not in page(local_client, "/p/nocturne/")
    assert PullRequest.objects.get(number=9020).state == "closed"


def test_the_shipped_config_is_what_these_pages_assume(local_client):
    from registry import get_registry

    assert get_registry().project("trio").forks is False
    assert SHIPPED_CONFIG.is_file()
