"""The pull request lists: / and /p/<project>/."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext

from github.fixtures import simulate_outage
from github.gateway import Participant, RowFacts
from pulls.models import PullRequest, Repository
from registry import get_registry
from runs.models import START_FAILED
from tests.follow_helpers import make_run
from tests.pulls_helpers import (
    NO_LOOP_TEST,
    SHIPPED_CONFIG,
    WITH_ALL_STRATEGIES,
    Spy,
    body,
    discover,
    gateway_from,
    post,
    shipped_data,
    switch,
)

TRIO = "nightscout/Trio"
NOCTURNE = "nightscout/nocturne"


@pytest.fixture(autouse=True)
def _loop_without_a_strategy(use_registry):
    """Written with Loop as the project that has no test (pulls_helpers.NO_LOOP_TEST); a test
    that needs another registry swaps it in over this one."""
    use_registry(NO_LOOP_TEST)


@pytest.fixture
def spy(db, use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()  # housekeeping, as before any page in a deployment
    spy.calls.clear()
    return spy


def page(client, path="/all/"):
    response = client.get(path)
    assert response.status_code == 200, path
    html = body(response)
    # a template comment that does not close on its line is printed as text
    assert "{#" not in html and "#}" not in html, path
    return html


def at(html, text):
    assert text in html, text
    return html.index(text)


def row(html, number):
    """The markup of one pull request's row."""
    start = html.index(f'<span class="muted mono">#{number}</span>')
    ends = [html.find(m, start) for m in ('<div class="prrow">', "<details", "</main>")]
    return html[html.rindex('<div class="prrow">', 0, start) : min(e for e in ends if e != -1)]


def below_tabs(html):
    """The page under its tab bar and its Filter menu, which are folded (<details>) too."""
    return html.split('class="list-refresh"', 1)[-1].split('class="toolbar-end"', 1)[-1]


def numbers(html):
    """The pull request numbers of the rows, in the order shown."""
    # the folded menus end it; a grouped list's own groups are details too, and are kept
    main = re.split(r'<details(?! class="prgroup)', below_tabs(html))[0]
    return [int(n) for n in re.findall(r'<span class="muted mono">#(\d+)</span>', main)]


def run_at(number, repo=TRIO, **kwargs):
    """A test run of a saved pull request, at its head unless `head_sha_at_request` says."""
    user = get_user_model().objects.get_or_create(username="example-dev")[0]
    return make_run(
        user, PullRequest.objects.get(repository__full_name=repo, number=number), **kwargs
    )


def with_facts(spy, number, repo=TRIO, **values):
    """Say what GitHub reports for one pull request (by default: passing, approved, 2 comments)."""
    head = spy.inner.get_pull(repo, number).head_sha
    base = {
        "checks": "success",
        "failed": 0,
        "running": 0,
        "passed": 3,
        "review": "approved",
        "comments": 2,
        "additions": 10,
        "deletions": 4,
    }
    spy.inner.facts[(repo, number)] = RowFacts(number, head, **{**base, **values})


# ---------------------------------------------------------------- the rows


def test_one_row_per_pull_request_newest_update_first(local_client, spy):
    html = page(local_client)
    # TandemKit's pull request is listed by Trio and Loop: still one row. OmnipodKit's too.
    assert numbers(html) == [9004, 9001, 9020, 9002, 9003, 9005]
    assert html.count("Settings screen: show time of last pump contact") == 1
    assert 'aria-current="page">All projects</a>' in html
    for heading in ("Pull request", "Reviews", "CI checks", "Agentic tests"):
        assert f"<span>{heading}</span>" in html
    # a repository of no project, and every fork, stay out
    assert "example-dev/Trio" not in html and "example-org" not in html


def test_a_repository_in_two_projects_gives_one_row_with_a_cell_for_each(
    local_client, use_registry, spy
):
    use_registry(WITH_ALL_STRATEGIES)
    html = page(local_client)
    kit = row(html, 9004)
    assert html.count("Settings screen: show time of last pump contact") == 1
    assert (
        'class="cell-project">Trio</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in kit
    )
    assert (
        'class="cell-project">Loop</span>'
        '<span class="pr-line"><span class="muted">Not tested</span></span>' in kit
    )
    assert 'class="cell-project"' not in row(html, 9001)  # one project: no need to say


def test_a_project_page_lists_only_that_projects_repositories_and_unknown_ones_are_404(
    local_client, spy
):
    html = page(local_client, "/p/loop/")
    assert 'href="/p/loop/" class="here" aria-current="page"' in html
    assert numbers(html) == [9004, 9010, 9005]
    # not in the list nor its filters (the tab bar's group forms offer every repository)
    assert "nightscout/Trio" not in html.split('id="pr-filters"')[1]
    assert local_client.get("/p/nothing/").status_code == 404
    assert local_client.get("/p/Trio/").status_code == 404


def test_each_row_has_its_tags_facts_and_age(local_client, spy):
    html = page(local_client)
    first = row(html, 9001)
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in first
    assert "Show override name on the Live Activity" in first
    assert '<span class="mono"><span title="nightscout/Trio">nightscout/Trio</span></span>' in first
    assert "example-dev" in first and re.search(r"updated [23] hours ago", first)
    assert '<span class="add">+10</span> <span class="del">\u22124</span>' in first
    assert '2<span class="sr-only"> comments</span>' in first
    assert "Fork" not in first and "Draft" not in first and "First-time" not in first
    assert "Not tested" in first
    second = row(html, 9002)
    assert ">Fork</span>" not in second  # from a fork, as most are: not worth a tag
    assert '<span class="tag alert">First-time contributor</span>' in second
    assert "updated 1 day ago" in second
    assert '<span class="label">ui</span>' in second
    assert '<span class="tag">Draft</span>' in row(html, 9003)


def test_the_checks_and_review_column_uses_words_and_nothing_when_unknown(local_client, spy):
    with_facts(spy, 9001)
    with_facts(spy, 9002, checks="failure", failed=2, passed=4, review="changes_requested")
    with_facts(spy, 9003, checks="pending", running=3, passed=0, review="review_required")
    with_facts(
        spy, 9004, repo="jwoglom/TandemKit", checks="pending", running=1, passed=5, review=""
    )
    with_facts(spy, 9005, repo="loopandlearn/OmnipodKit", checks="", passed=0, comments=0)
    html = page(local_client)
    first = row(html, 9001)
    assert re.search(r'class="ci ci-success">Checks passed</a>', first)
    assert '<span class="rv rv-approved">Approved</span>' in first
    second = row(html, 9002)
    assert 'class="ci ci-failure">2 failed</a>' in second
    assert '<span class="rv rv-changes">Changes requested</span>' in second
    third = row(html, 9003)
    assert 'class="ci ci-running">Checks running</a>' in third
    assert '<span class="rv rv-requested">Review required</span>' in third
    fourth = row(html, 9004)
    assert 'class="ci ci-running">1 running</a>' in fourth
    assert '<span class="rv rv-none">No review</span>' in fourth
    fifth = row(html, 9005)
    assert 'class="ci ' not in fifth  # no checks: nothing, not "passed"
    assert "comments" not in fifth  # and no comment count when there are none


def test_facts_about_an_older_head_commit_are_not_shown(local_client, spy):
    html = page(local_client)
    assert "Checks passed" in row(html, 9001)
    PullRequest.objects.filter(number=9001).update(head_sha="b" * 40)
    html = page(local_client)
    old = row(html, 9001)
    assert "Checks passed" not in old and "Approved" not in old and "No review" not in old
    assert "+10" not in old and "comments" not in old
    assert "Show override name on the Live Activity" in old  # the row itself is still there
    assert "Checks passed" in row(html, 9002)


def test_the_reviews_column_names_who_reviewed_or_commented_and_where_they_stand(local_client, spy):
    people = (
        Participant("another-example", "approved"),
        Participant("sample-contributor", "changes_requested"),
        Participant("example-reviewer", "commented"),
    )
    with_facts(spy, 9001, review="changes_requested", people=people)
    many = tuple(Participant(f"person-{n}", "commented") for n in range(7))
    with_facts(spy, 9002, checks="", passed=0, people=many)
    html = page(local_client)
    first = row(html, 9001)
    reviews = first.split('class="prrow-reviews">')[1].split('class="prrow-checks">')[0]
    assert reviews.index("Changes requested") < reviews.index("another-example")
    assert (
        '<li class="who-approved"><span class="sr-only">approved: </span>another-example</li>'
    ) in reviews
    assert (
        '<li class="who-changes"><span class="sr-only">asked for changes: </span>'
        "sample-contributor</li>"
    ) in reviews
    assert '<li class="who-commented"><svg class="ico"' in reviews
    assert '<span class="sr-only">commented: </span>example-reviewer</li>' in reviews
    assert "Checks passed" in first.split('class="prrow-checks">')[1]
    second = row(html, 9002)
    assert second.count('<li class="who-commented">') == 3
    assert 'title="person-3, person-4, person-5, person-6">+4 more</li>' in second
    assert "person-2<" in second and "person-3<" not in second
    checks = second.split('class="prrow-checks">')[1].split("</div>")[0]
    assert '<span class="muted">No checks</span>' in checks  # read, and there are no checks


def test_pull_requests_with_no_facts_read_yet_show_none(local_client, spy):
    spy.inner.facts_down = True
    html = page(local_client)
    first = row(html, 9001)
    assert "Checks" not in first and "+10" not in first
    assert "No review" not in first and "Approved" not in first and 'class="who"' not in first
    assert 'class="prrow-reviews">' in first and 'class="prrow-checks">' in first
    assert ">No checks<" not in first  # not known, which is not the same as no checks


def test_titles_authors_and_labels_from_outside_are_escaped(local_client, use_gateway):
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
    for path in ("/p/nocturne/", "/search/?q=alert"):  # a row, and a search result
        html = page(local_client, path)
        assert "<script>alert" not in html and "<img src=x" not in html
        assert "&lt;script&gt;alert(&#x27;t&#x27;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in page(local_client, "/p/nocturne/")


def test_rows_have_no_test_button_or_view_only_whoever_looks(local_client, use_registry, spy):
    """Starting a test is on the pull request's Agentic testing tab, not in the lists."""
    use_registry(WITH_ALL_STRATEGIES)
    for login in ("example-dev", "another-example", "sample-contributor"):
        switch(local_client, login)
        for path in ("/all/", "/p/trio/", "/p/loop/"):
            html = page(local_client, path)
            assert "Test</a>" not in html and "View only" not in html, (login, path)
            assert "/testing/" not in html.split('<div class="prlist')[1], (login, path)


def test_a_project_with_no_test_is_left_off_the_home_page_and_listed_on_its_own(local_client, spy):
    html = page(local_client)
    assert "#9010" not in html
    assert "#9020" in html  # Nocturne has its browser test, so it is on the home page
    assert "no test set up yet" not in html and "<details" not in below_tabs(html)
    assert "No test set up</span>" not in html  # the rows shown have one
    # they are still read, so search finds them
    assert "#9010" in page(local_client, "/search/?q=carb")
    # on its own page, the rows are there as usual
    own = page(local_client, "/p/loop/")
    assert "<details" not in below_tabs(own)
    loop = row(own, 9010)
    assert "No test set up</span>" in loop
    assert "Not tested</span>" in row(page(local_client, "/p/nocturne/"), 9020)
    # a repository Trio lists too has a test there, but this page shows Loop's side only
    assert "No test set up</span>" not in row(page(local_client, "/p/trio/"), 9004)


def test_rockit_lists_pull_requests_in_any_repository_of_its_organisation(
    local_client, use_gateway
):
    data = shipped_data()
    data["pulls"].append(
        {
            "repo": "Nascence-Biomed/rockit-interfaces",
            "number": 3,
            "title": "Rename a settings key",
            "author": "example-dev",
        }
    )
    use_gateway(gateway_from(data))
    discover()  # housekeeping: the organisation's repositories
    own = page(local_client, "/p/rockit/")
    assert "Rename a settings key" in own
    assert "Not tested</span>" in row(own, 3)  # its emulator test is offered (a submodule)
    # with a strategy, among all pull requests; not among Your projects (nobody here is involved)
    assert "Rename a settings key" in page(local_client)
    assert "Rename a settings key" not in page(local_client, "/")


def test_trio_includes_a_repository_with_a_pull_request_found_by_discovery(local_client, spy):
    assert "Pod status wording" in page(local_client, "/p/trio/")
    assert "Pod status wording" in page(local_client, "/p/loop/")  # Loop lists it too


# ---------------------------------------------------------------- needs a test


def needing(client):
    """The rows the "Needs a test" chip keeps."""
    return numbers(page(client, "/all/?needs=1"))


def test_a_pull_request_needs_a_test_until_one_was_started_at_its_head(local_client, spy):
    html = page(local_client)
    assert 'class="needs"' not in html  # the rows carry no label: the chip and the sort use it
    # open, not a draft (9003), and a project with a test lists it
    assert needing(local_client) == [9004, 9001, 9020, 9002, 9005]

    run_at(9001, state="completed", conclusion="success")
    run_at(9002, head_sha_at_request="c" * 40)  # tested, but before the latest push
    run_at(9004, repo="jwoglom/TandemKit", state=START_FAILED)  # never started
    run_at(9005, repo="loopandlearn/OmnipodKit", state="completed", conclusion="cancelled")
    assert needing(local_client) == [9004, 9020, 9002, 9005]
    run_at(9002, state="in_progress")  # a test under way counts
    assert needing(local_client) == [9004, 9020, 9005]


def test_one_query_decides_which_rows_need_a_test(local_client, spy):
    page(local_client)  # the first visit saves everything and signs the person in
    for number in (9001, 9002):
        run_at(number, state="completed", conclusion="success")
    with CaptureQueriesContext(connection) as queries:
        page(local_client)
    asked = 'SELECT "runs_testrun"."pull_id" AS "pull_id", "runs_testrun"."head_sha_at_request" AS'
    # (the latest test shown in each row is asked for apart from this)
    assert sum(q["sql"].startswith(asked) for q in queries) == 1


def test_the_needs_chip_and_the_sort_put_what_needs_a_test_first(local_client, spy):
    page(local_client)
    run_at(9001, state="completed", conclusion="success")
    only = page(local_client, "/all/?needs=1")
    assert numbers(only) == [9004, 9020, 9002, 9005]
    assert 'name="needs" value="1" checked' in only
    assert numbers(page(local_client, "/all/?sort=needs")) == [9004, 9020, 9002, 9005, 9001, 9003]
    newest_first = [9004, 9001, 9020, 9002, 9003, 9005]
    assert numbers(page(local_client, "/all/?sort=updated")) == newest_first
    assert numbers(page(local_client, "/all/?dir=asc")) == newest_first[::-1]
    # the older word for that order, as in a link saved before the direction was its own choice
    assert numbers(page(local_client, "/all/?sort=oldest")) == newest_first[::-1]
    # what needs a test stays first whichever way the rest run
    assert numbers(page(local_client, "/all/?sort=needs&dir=asc")) == [
        9005,
        9002,
        9020,
        9004,
        9003,
        9001,
    ]


# ---------------------------------------------------------------- filters and sort


def test_filters_narrow_the_list_and_live_in_the_address(local_client, spy):
    by_repo = page(local_client, "/all/?repo=jwoglom/TandemKit")
    assert numbers(by_repo) == [9004]
    assert (
        '<option value="jwoglom/TandemKit" title="jwoglom/TandemKit" selected>'
        "jwoglom/TandemKit</option>" in by_repo
    )

    mine = page(local_client, "/all/?mine=1")
    assert numbers(mine) == [9004, 9001, 9005]  # example-dev's
    assert 'name="mine" value="1" checked' in mine
    switch(local_client, "sample-contributor")
    assert numbers(page(local_client, "/all/?mine=1")) == [9020, 9002]

    no_drafts = page(local_client, "/all/?hide_drafts=1")
    assert 9003 not in numbers(no_drafts) and 9001 in numbers(no_drafts)
    assert 'name="hide_drafts" value="1" checked' in no_drafts
    switch(local_client, "example-dev")
    both = page(local_client, "/p/trio/?mine=1&hide_drafts=1")
    assert numbers(both) == [9004, 9001, 9005]
    unchecked = page(local_client)
    assert " checked" not in unchecked.split("data-filter-menu")[1].split("</details>")[0]
    # the repository list holds every repository of the projects shown, whatever the filter: on
    # the home page, those with a test set up
    options = re.findall(r'<option value="([^"]+)"', by_repo.split('name="repo"')[1])
    assert "nightscout/Trio" in options and "LoopKit/Loop" not in options
    loop = page(local_client, "/p/loop/")
    assert "LoopKit/Loop" in re.findall(r'<option value="([^"]+)"', loop.split('name="repo"')[1])


def test_the_search_box_narrows_the_list_by_what_the_rows_say(local_client, spy):
    everything = numbers(page(local_client, "/all/"))
    assert len(everything) > 1
    # by repository (either part of the name, without regard to case), as the box is sent
    assert numbers(page(local_client, "/all/?q=tandemkit")) == [9004]
    assert numbers(page(local_client, "/all/?q=jwoglom%2Ftandem")) == [9004]
    # by number, with or without the sign, and as repo#number
    assert numbers(page(local_client, "/all/?q=9002")) == [9002]
    assert numbers(page(local_client, "/all/?q=%239002")) == [9002]
    assert numbers(page(local_client, "/all/?q=Trio%239002")) == [9002]
    # by author, and by a pull request's title
    assert numbers(page(local_client, "/all/?q=sample-contributor")) == [9020, 9002]
    title = PullRequest.objects.get(number=9001).title
    assert 9001 in numbers(page(local_client, "/all/?q=" + title.split()[0].upper()))
    # every word has to be found; the words may be anywhere in the details
    assert numbers(page(local_client, "/all/?q=sample-contributor+tandemkit")) == []
    assert numbers(page(local_client, "/all/?q=+++")) == everything
    # it works with the other filters, and the box shows what was searched
    assert numbers(page(local_client, "/all/?q=example-dev&repo=jwoglom/TandemKit")) == [9004]
    html = page(local_client, "/all/?q=tandemkit&mine=1")
    assert 'id="list-q" name="q" form="pr-filters" value="tandemkit"' in html
    assert 'id="pr-filters"' in html
    # the nav band's own search does not echo it
    assert 'id="app-q" name="q" value=""' in html


def test_a_search_with_no_match_says_so_and_offers_to_clear_it(local_client, spy):
    html = page(local_client, "/all/?q=zzzz-no-such-thing")
    assert "No open pull requests match." in html
    assert '<a href="/all/">Clear filters</a>' in html
    assert 'value="zzzz-no-such-thing"' in html


def test_the_sort_menu_has_the_three_orders_and_keeps_the_one_chosen(local_client, spy):
    html = page(local_client, "/all/?sort=created")
    menu = html.split('name="sort"')[1].split("</select>")[0]
    assert re.findall(r'value="(\w+)"[^>]*>([^<]*)<', menu) == [
        ("updated", "Updated date"),
        ("created", "Created date"),
        ("needs", "Needs a test first"),
    ]
    assert '<option value="created" selected>' in menu
    assert '<option value="updated" selected>' in page(local_client).split('name="sort"')[1]
    # an order that does not exist is the default
    assert numbers(page(local_client, "/all/?sort=nonsense")) == numbers(page(local_client))


def test_nothing_matching_the_filters_says_so_and_offers_to_clear_them(local_client, spy):
    html = page(local_client, "/p/nocturne/?mine=1")
    assert "No open pull requests match." in html
    assert '<a href="/p/nocturne/">Clear filters</a>' in html
    assert "prrow" not in html.replace('class="prrow-', "")
    assert "No open pull requests match." not in page(local_client, "/p/nocturne/")
    ignored = page(local_client, "/all/?repo=nobody/nothing")
    assert "No open pull requests match." in ignored


def test_a_list_with_nothing_open_and_no_filter_just_says_so(local_client, use_gateway):
    data = shipped_data()
    data["pulls"] = [p for p in data["pulls"] if p["repo"] != "nightscout/nocturne"]
    use_gateway(gateway_from(data))
    html = page(local_client, "/p/nocturne/")
    assert "No open pull requests." in html and "Clear filters" not in html


def test_no_mock_up_is_left_on_the_lists(local_client, spy):
    html = page(local_client, "/all/?v=2")
    assert "Mock-up" not in html and 'name="v"' not in html
    assert not re.search(r'(href|action)="[^"]*v=2', html)
    assert 'action="/search/"' in html


# ---------------------------------------------------------------- reading and refreshing


def test_the_page_reads_only_the_repositories_it_shows_and_only_when_stale(
    local_client, spy, clock
):
    def read(call):
        return [c[1] for c in spy.calls if c[0] == call]

    page(local_client, "/p/nocturne/")
    assert read("list_open_pulls") == read("row_facts") == ["nightscout/nocturne"]
    spy.reset()
    page(local_client, "/all/?repo=nightscout/Trio")
    assert read("list_open_pulls") == read("row_facts") == ["nightscout/Trio"]
    spy.reset()

    clock.advance(179)
    page(local_client, "/all/?repo=nightscout/Trio")
    assert spy.count("list_open_pulls") == 0 and spy.count("row_facts") == 0
    clock.advance(2)
    page(local_client, "/all/?repo=nightscout/Trio")
    # the list is read again; nothing in it changed, and its facts are younger than ten minutes
    assert spy.count("list_open_pulls") == 1 and spy.count("row_facts") == 0
    # a whole-list view reads every repository once, in parallel, and the facts of those that
    # have something open and no facts yet
    spy.reset()
    page(local_client)
    listed = read("list_open_pulls")
    assert len(listed) == 37 and "nightscout/nocturne" in set(listed)
    assert {"Nascence-Biomed/rockit", "Nascence-Biomed/rockit-interfaces"} <= set(listed)
    assert {"open-source-aid/guidelines", "open-source-aid/adapter-trio"} <= set(listed)
    assert {"nightscout/ESP-Sim", "jwoglom/faketandem", "LoopKit/pod"} <= set(listed)
    with_open = {p.repo for p in spy.inner.pulls if p.state == "open"}
    assert set(read("row_facts")) == {r for r in listed if r in with_open} - {TRIO, NOCTURNE}
    assert 0 < spy.count("row_facts") < 30
    # once the facts are older than ten minutes, a list view reads them again
    spy.reset()
    clock.advance(600)
    page(local_client, "/all/?repo=nightscout/Trio")
    assert read("row_facts") == [TRIO]


def test_the_age_of_the_list_is_shown(local_client, spy, clock):
    assert "Updated just now · " in page(local_client)
    clock.advance(150)
    assert "Updated 2m ago · " in page(local_client)
    clock.advance(100)  # now older than three minutes: read again
    assert "Updated just now · " in page(local_client)


def test_refresh_reads_again_now_and_returns_to_the_same_view(local_client, spy):
    page(local_client, "/p/trio/?mine=1")
    spy.reset()
    response = post(local_client, "/p/trio/?mine=1&hide_drafts=1")
    assert response.status_code == 302
    assert response["Location"] == "/p/trio/?mine=1&hide_drafts=1"
    assert spy.count("list_open_pulls") == 18  # every Trio repository, however fresh
    # and the facts of each one with something open, however fresh
    with_open = {p.repo for p in spy.inner.pulls if p.state == "open"}
    read = [c[1] for c in spy.calls if c[0] == "list_open_pulls"]
    assert sorted(c[1] for c in spy.calls if c[0] == "row_facts") == sorted(
        r for r in read if r in with_open
    )
    assert spy.count("row_facts") == 3
    assert "Refresh</button>" in page(local_client, "/p/trio/")


def test_refresh_needs_the_csrf_token(local_client, spy):
    local_client.get("/all/")
    assert local_client.post("/all/").status_code == 403


# ---------------------------------------------------------------- Refresh's cooldown


def reads(spy):
    """The GitHub reads behind the lists, since the spy was last reset."""
    return [c for c in spy.calls if c[0] in ("list_open_pulls", "row_facts")]


def refresh_line(html):
    return html.split('class="list-refresh"')[1].split("</form>")[0]


def test_a_second_refresh_within_a_minute_reads_nothing_and_says_when_it_was(
    local_client, spy, clock, settings
):
    assert settings.PULLS_REFRESH_COOLDOWN_SECONDS == 60
    page(local_client, "/p/trio/")
    post(local_client, "/p/trio/")
    assert "Updated just now · " in refresh_line(page(local_client, "/p/trio/"))
    spy.reset()
    clock.advance(20)
    response = post(local_client, "/p/trio/")
    assert response.status_code == 302 and response["Location"] == "/p/trio/"
    assert reads(spy) == []
    html = page(local_client, "/p/trio/")
    assert "Refreshed 20 seconds ago · " in refresh_line(html)
    assert "Updated" not in refresh_line(html)
    assert reads(spy) == []
    # said once, on the page the press led to
    assert "Updated just now · " in refresh_line(page(local_client, "/p/trio/"))


def test_a_refresh_after_the_cooldown_reads_everything_facts_too(local_client, spy, clock):
    post(local_client, "/p/trio/")
    spy.reset()
    clock.advance(61)  # the facts are a minute old: well within their own ten minutes
    post(local_client, "/p/trio/")
    assert spy.count("list_open_pulls") == 18
    assert sorted(c[1:] for c in spy.calls if c[0] == "row_facts") == sorted(
        [(TRIO, 3), ("jwoglom/TandemKit", 1), ("loopandlearn/OmnipodKit", 1)]
    )
    assert "Updated just now · " in refresh_line(page(local_client, "/p/trio/"))


def test_everyone_shares_the_cooldown(local_client, spy, clock):
    from django.test import Client

    post(local_client, "/p/trio/")  # example-dev
    other = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
    switch(other, "sample-contributor")
    spy.reset()
    clock.advance(30)
    post(other, "/p/trio/")
    assert reads(spy) == []
    assert "Refreshed 30 seconds ago · " in refresh_line(page(other, "/p/trio/"))


def test_the_cooldown_is_per_repository(local_client, spy, clock):
    post(local_client, "/p/nocturne/")
    spy.reset()
    clock.advance(10)
    post(local_client, "/all/")  # every repository but Nocturne's, which was refreshed just now
    listed = [c[1] for c in spy.calls if c[0] == "list_open_pulls"]
    read = Repository.objects.filter(fetched_at__isnull=False)
    assert len(listed) == read.count() - 1 and NOCTURNE not in listed
    assert NOCTURNE not in [c[1] for c in spy.calls if c[0] == "row_facts"]
    assert "Refreshed 10 seconds ago · " in refresh_line(page(local_client))
    spy.reset()
    clock.advance(10)
    post(local_client, "/p/trio/")  # all of Trio's were refreshed by the press on /
    assert reads(spy) == []
    clock.advance(41)  # Nocturne's press is a minute old, the others' not yet
    post(local_client, "/all/")
    assert [c[1] for c in reads(spy)] == [NOCTURNE, NOCTURNE]


def test_the_cooldown_is_a_setting_and_sync_prs_ignores_it(local_client, spy, clock, settings):
    from django.core.management import call_command

    settings.PULLS_REFRESH_COOLDOWN_SECONDS = 5
    post(local_client, "/p/nocturne/")
    spy.reset()
    clock.advance(6)
    post(local_client, "/p/nocturne/")
    assert [c[0] for c in reads(spy)] == ["list_open_pulls", "row_facts"]
    spy.reset()
    call_command("sync_prs", "nocturne")  # an operator's "now" is not held back
    assert [c[0] for c in reads(spy)] == ["list_open_pulls", "row_facts"]
    spy.reset()
    post(local_client, "/p/nocturne/")  # but it counts as a refresh
    assert reads(spy) == []


def test_a_github_outage_shows_the_saved_list_and_says_when_it_is_from(local_client, spy, clock):
    page(local_client)
    saved = Repository.objects.get(full_name=TRIO).fetched_at
    clock.advance(400)
    simulate_outage(True)
    html = page(local_client, "/p/trio/")
    assert (
        f"Showing the list as of {saved.strftime('%H:%M')}. GitHub could not be reached just now."
    ) in html
    assert "Show override name on the Live Activity" in html  # the saved data
    assert "Checks passed" in row(html, 9001)  # and the saved facts
    assert PullRequest.objects.filter(repository__full_name=TRIO, state="open").count() == 3
    simulate_outage(False)
    assert "GitHub could not be reached" not in page(local_client, "/p/trio/")


def test_a_first_read_during_an_outage_is_an_empty_list_with_a_notice(local_client, spy):
    local_client.get("/strategies/")  # the person's access is known before GitHub goes away
    simulate_outage(True)
    html = page(local_client, "/p/nocturne/")
    assert "GitHub could not be reached just now." in html
    assert "#9020" not in html


def test_facts_that_cannot_be_read_do_not_put_a_notice_on_the_list(local_client, spy, clock):
    spy.inner.facts_down = True
    html = page(local_client, "/p/trio/")
    assert "GitHub could not be reached" not in html
    assert "Show override name on the Live Activity" in html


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


def test_the_repository_filter_is_a_select_that_app_js_makes_a_box_to_type_in(local_client):
    """The page sends a plain select (what is submitted, and all there is without JavaScript);
    app.js turns every select[data-combobox] into a box that narrows its options as you type."""
    from pathlib import Path

    from django.conf import settings

    html = page(local_client, "/all/?repo=nightscout/Trio")
    select = html.split('<select name="repo"')[1].split("</select>")[0]
    assert select.startswith(" data-combobox data-combobox-placeholder=")
    assert '<option value="">All</option>' in select
    assert '<option value="nightscout/Trio" title="nightscout/Trio" selected>' in select
    assert select.count("<option") > 10
    script = (Path(settings.BASE_DIR) / "static" / "js" / "app.js").read_text()
    combobox = script.split("select[data-combobox]")[1]
    assert 'setAttribute("role", "combobox")' in combobox and "aria-activedescendant" in combobox
    # option text is put in as text, never as markup
    assert "innerHTML" not in combobox and "insertAdjacentHTML" not in combobox


def created(number, days_ago):
    """Say when a saved pull request was opened."""
    moment = datetime(2026, 1, 1, tzinfo=UTC) - timedelta(days=days_ago)
    PullRequest.objects.filter(number=number).update(created_at=moment)


def test_the_created_order_goes_by_when_each_was_opened(local_client, spy):
    page(local_client)
    assert not PullRequest.objects.filter(state="open", created_at=None).exists()
    opened = [9003, 9005, 9020, 9001, 9004, 9002]  # newest first
    for days, number in enumerate(opened, start=40):
        created(number, days)
    assert numbers(page(local_client, "/all/?sort=created")) == opened
    assert numbers(page(local_client, "/all/?sort=created&dir=asc")) == opened[::-1]


def test_the_direction_link_turns_the_order_round_and_keeps_the_rest(local_client, spy):
    html = page(local_client, "/all/?mine=1&sort=created&page=2")
    assert 'class="tool-dir" href="/all/?mine=1&amp;sort=created&amp;dir=asc"' in html
    assert 'name="dir"' not in html
    html = page(local_client, "/all/?sort=created&dir=asc")
    assert 'class="tool-dir" href="/all/?sort=created"' in html
    assert '<input type="hidden" name="dir" value="asc">' in html  # kept when a menu changes
    assert 'class="tool-dir" href="/all/?sort=updated"' in page(local_client, "/all/?sort=oldest")
    assert 'class="tool-dir" href="/all/?dir=asc"' in page(local_client)


def test_the_filter_menu_holds_the_four_boxes_and_counts_those_ticked(local_client, spy):
    html = page(local_client, "/all/?mine=1&branches=all")
    menu = html.split("data-filter-menu")[1].split("</details>")[0]
    assert re.findall(r'name="(\w+)" value="\w+"( checked)?>([^<]+)<', menu) == [
        ("needs", "", "Needs a test"),
        ("mine", " checked", "Mine"),
        ("hide_drafts", "", "Hide drafts"),
        ("branches", " checked", "Show all branches"),
    ]
    assert 'class="tool-count">2<' in menu
    assert "tool-count" not in page(local_client)


def headings(html):
    return re.findall(
        r'<h2 class="prgroup-name">([^<]+) <span class="prgroup-count">(\d+)</span>', html
    )


def test_a_list_has_no_headings_unless_grouped(local_client, spy):
    assert headings(page(local_client)) == []
    assert headings(page(local_client, "/all/?group=nonsense")) == []
    menu = page(local_client, "/all/?group=repo").split('name="group"')[1].split("</select>")[0]
    assert re.findall(r'value="(\w*)"( selected)?>([^<]*)<', menu) == [
        ("", "", "None"),
        ("project", "", "Project"),
        ("repo", " selected", "Repository"),
        ("assignee", "", "Assignee"),
        ("author", "", "Author"),
        ("status", "", "Status"),
    ]


def test_grouped_by_status_the_headings_come_in_review_order(local_client, spy):
    page(local_client)
    for number, decision in (
        (9001, "review_required"),
        (9002, "approved"),
        (9003, "changes_requested"),
        (9004, ""),
        (9005, "approved"),
        (9020, "review_required"),
    ):
        pr = PullRequest.objects.get(number=number)
        PullRequest.objects.filter(pk=pr.pk).update(
            review_decision=decision, facts_sha=pr.head_sha, facts_at=pr.updated_at
        )
    html = page(local_client, "/all/?group=status")
    assert headings(html) == [
        ("Approved", "2"),
        ("Changes requested", "1"),
        ("Review required", "2"),
        ("No review", "1"),
    ]
    # within a heading, the order asked for
    assert numbers(html) == [9002, 9005, 9003, 9001, 9020, 9004]
    assert numbers(page(local_client, "/all/?group=status&dir=asc")) == [
        9005,
        9002,
        9003,
        9020,
        9001,
        9004,
    ]


def test_grouped_by_repository_the_headings_are_the_repositories_by_name(local_client, spy):
    html = page(local_client, "/all/?group=repo")
    found = headings(html)
    names = [name for name, _ in found]
    assert len(names) > 1 and names == sorted(names, key=str.lower)
    assert sum(int(count) for _, count in found) == len(numbers(html))


def test_a_grouped_list_is_one_page_whose_groups_fold(local_client, spy, settings):
    settings.PULLS_PAGE_SIZE = 2
    assert 'class="pager"' in page(local_client)  # ungrouped, still cut into pages
    html = page(local_client, "/all/?group=repo&page=2")
    assert 'class="pager"' not in html
    found = headings(html)
    assert len(numbers(html)) == sum(int(count) for _, count in found) > 2
    # each group is open until folded, under its heading
    boxes = re.findall(
        r'<details class="prgroup-box" id="([\w-]+)" open data-prgroup="([^"]+)">', html
    )
    assert [name for _, name in boxes] == [name for name, _ in found]
    assert len({anchor for anchor, _ in boxes}) == len(boxes)


def test_a_grouped_list_has_the_list_of_its_groups_beside_it(local_client, spy):
    html = page(local_client, "/all/?group=repo")
    index = html.split("data-prindex>")[1].split("</nav>")[0]
    boxes = re.findall(r'<details class="prgroup-box" id="([\w-]+)"', html)
    links = re.findall(
        r'<a href="#([\w-]+)" data-prindex-link>'
        r'<span class="prindex-name" title="[^"]*">([^<]+)</span> '
        r'<span class="prindex-count">(\d+)</span>',
        index,
    )
    assert [anchor for anchor, _, _ in links] == boxes
    assert [(name, count) for _, name, count in links] == headings(html)
    # A name too long for the list is cut short there, and shown whole on hover
    assert re.findall(r'<span class="prindex-name" title="([^"]*)">([^<]+)</span>', index) == [
        (name, name) for _, name, _ in links
    ]
    # Jump to, for a narrower screen, offers the same; it and the buttons wait for app.js
    assert re.findall(r'<option value="([\w-]+)">', index) == boxes
    assert index.count("hidden data-prindex-tool") == 3
    assert "data-prindex" not in page(local_client)


def test_a_long_group_shows_its_first_rows_and_folds_the_rest(local_client, spy, monkeypatch):
    from pulls import listing

    monkeypatch.setattr(listing, "GROUP_SHOWN", 1)
    html = page(local_client, "/all/?group=repo")
    found = headings(html)
    long = [(name, int(count)) for name, count in found if int(count) > 1]
    assert long
    assert html.count('<details class="prgroup-more">') == len(long)
    for _, count in long:
        assert f'<summary class="prgroup-more-btn">Show all {count}</summary>' in html
    # folded, the rest are still on the page
    assert len(numbers(html)) == sum(int(count) for _, count in found)


def test_each_group_gets_its_own_page_id():
    from pulls import listing

    def row(group):
        return listing.Row(pr=None, cells=(), updated="", group=group)

    found = listing.sections([row("A/B"), row("A/B"), row("a-b"), row("")])
    assert [(s.heading, s.anchor, len(s.rows)) for s in found] == [
        ("A/B", "group-ab", 2),
        ("a-b", "group-a-b", 1),
        ("", "group-other", 1),
    ]
    clash = listing.sections([row("A B"), row("a-b")])
    assert [s.anchor for s in clash] == ["group-a-b", "group-a-b-2"]


def test_grouped_by_project_a_shared_pull_request_is_under_each_project(
    local_client, use_registry, spy
):
    # /all/ is the worklist of the projects with a test: no heading for one without
    assert "Loop" not in [name for name, _ in headings(page(local_client, "/all/?group=project"))]
    use_registry(WITH_ALL_STRATEGIES)
    plain = numbers(page(local_client))
    html = page(local_client, "/all/?group=project")
    found = headings(html)
    names = [name for name, _ in found]
    assert names[:2] == ["Trio", "Loop"]
    assert names == [p.name for p in get_registry().projects if p.name in names]
    listed = numbers(html)
    assert set(listed) == set(plain)
    assert listed.count(9004) == 2  # TandemKit's, which Trio and Loop both list
    assert sum(int(count) for _, count in found) == len(listed)
    # each of its rows is about the project it is under, so neither says which project
    assert 'class="cell-project"' not in html
    trio, loop = (
        part.split("#9004")[0].rsplit('<a href="', 1)[1] for part in html.split("</h2>")[1:3]
    )
    assert "project=trio" in trio and "project=loop" in loop


def test_the_filter_box_has_the_parts_app_js_swaps_as_someone_types(local_client, spy):
    """app.js fetches the filtered page and puts in its parts marked data-list-part, so a page with
    no match needs them as much as one with rows."""
    for path in ("/all/", "/all/?group=repo", "/all/?q=nothing-is-called-this"):
        html = page(local_client, path)
        parts = re.findall(r'data-list-part="(\w+)"', html)
        assert parts == ["updated", "direction", "results"], path
        count = re.search(r'data-list-part="results" data-count="(\d+)"', html)[1]
        assert int(count) == len(numbers(html)), path
        results = html.split('data-list-part="results"')[1]
        assert "hidden data-list-failed" in results and "data-list-search" not in results
    assert "data-list-status" in html  # says how many are left
