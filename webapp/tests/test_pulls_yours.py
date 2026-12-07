"""Your projects, the home page: the pull requests of every repository of each project the
person may start tests in, and nothing else; every project at /all/; the lists' pages."""

import re

import pytest

from github.fixtures import simulate_outage
from tests.pulls_helpers import Spy, body, discover, gateway_from, shipped_data, switch


@pytest.fixture
def spy(db, use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    spy.reset()
    return spy


def numbers(html):
    """The pull request numbers of the rows, in the order shown."""
    return [int(n) for n in re.findall(r'<span class="muted mono">#(\d+)</span>', html)]


def page(client, path="/"):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


# ---------------------------------------------------------------- whose projects


def test_the_home_page_lists_only_the_projects_you_may_start_tests_in(local_client, spy):
    # example-dev may start Trio's tests (its team), not Loop's
    trio = page(local_client)
    assert set(numbers(trio)) == {9001, 9002, 9003, 9004, 9005}  # Trio's root and its kits
    assert 9010 not in numbers(trio)  # LoopKit/Loop: Loop's only
    assert 'class="cell-project"' not in trio  # one project: its name is not needed
    assert 'aria-current="page">Your projects</a>' in trio
    # another-example may start Loop's (write on LoopWorkspace), not Trio's
    switch(local_client, "another-example")
    loop = page(local_client)
    assert set(numbers(loop)) == {9004, 9005, 9010}
    assert not {9001, 9002, 9003} & set(numbers(loop))


def test_every_project_is_at_all(local_client, spy):
    everything = page(local_client, "/all/")
    assert {9001, 9004, 9005, 9010} <= set(numbers(everything))
    assert 'aria-current="page">All projects</a>' in everything


def test_your_projects_are_also_at_their_own_address_with_its_query(local_client, spy):
    """/mine/ was the home page's old address; it now always shows Your projects, which the home
    page does too unless the person chose to open another tab first (hometabs)."""
    mine = page(local_client, "/mine/?repo=jwoglom/TandemKit")
    assert numbers(mine) == [9004]
    assert 'aria-current="page">Your projects</a>' in mine


def test_someone_who_may_start_no_test_never_reaches_it(local_client, spy):
    """The gate refuses them first: they pass no project's rule."""
    switch(local_client, "no-access-example")
    response = local_client.get("/")
    assert response.status_code == 403


def test_an_outage_while_checking_access_is_the_unavailable_page(local_client, spy, settings):
    settings.ACCESS_RECHECK_SECONDS = -1  # every page asks GitHub again
    simulate_outage(True)
    assert local_client.get("/").status_code == 503


def test_the_filters_narrow_your_projects_too(local_client, spy):
    only = page(local_client, "/?repo=jwoglom/TandemKit")
    assert numbers(only) == [9004]


# ---------------------------------------------------------------- pages


def test_a_long_list_is_cut_into_pages_that_keep_the_filters(local_client, spy, settings):
    settings.PULLS_PAGE_SIZE = 2
    first = page(local_client, "/all/?sort=updated")
    everything = numbers(page(local_client, "/all/?sort=updated&page=1"))
    assert len(numbers(first)) == 2
    assert "Page 1 of " in first and "1\u20132 of " in first
    assert 'rel="prev"' not in first
    [next_link] = re.findall(r'<a href="([^"]+)" rel="next">', first)
    assert next_link == "?sort=updated&amp;page=2"
    second = page(local_client, "/all/?sort=updated&page=2")
    assert numbers(second) != numbers(first) and len(numbers(second)) <= 2
    assert 'rel="prev"' in second
    assert numbers(first) == everything


@pytest.mark.parametrize(("asked", "shown"), [("999", "last"), ("nope", "first"), ("0", "last")])
def test_a_page_out_of_range_shows_the_nearest_one(local_client, spy, settings, asked, shown):
    settings.PULLS_PAGE_SIZE = 2
    html = page(local_client, f"/all/?page={asked}")
    pages = int(re.search(r"Page \d+ of (\d+)", html).group(1))
    expected = pages if shown == "last" else 1
    assert f"Page {expected} of {pages}" in html


def test_one_page_shows_no_pager(local_client, spy):
    html = page(local_client)
    assert 'class="pager"' not in html
