"""The nav band's search: a pull request link, a number, or words from a title or an author."""

import re

import pytest

from github.fixtures import simulate_outage
from pulls import sync
from pulls.models import PullRequest, Repository
from pulls.views import PULL_LINK
from tests.follow_helpers import make_pull
from tests.pulls_helpers import (
    FORKS_ON,
    STRANGER_FORK,
    WITH_ALL_STRATEGIES,
    Spy,
    body,
    gateway_from,
    shipped_data,
    with_stranger_fork,
)

GOOD = "https://github.com/example-dev/Trio/pull/12"
TRIO = "nightscout/Trio"


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(shipped_data())))


def search(client, query):
    return client.get("/search/", {"q": query})


def results(client, query):
    response = search(client, query)
    assert response.status_code == 200, query
    return body(response)


def numbers(html):
    return [int(n) for n in re.findall(r'<span class="muted mono">#(\d+)</span>', html)]


def row(html, number):
    start = html.index(f'<span class="muted mono">#{number}</span>')
    ends = [html.find(m, start) for m in ('<div class="prrow">', "</main>")]
    return html[html.rindex('<div class="prrow">', 0, start) : min(e for e in ends if e != -1)]


def saved(client):
    """Let the lists save the open pull requests of every project."""
    assert client.get("/all/").status_code == 200


# ---------------------------------------------------------------- the box itself


def test_an_empty_search_goes_to_the_home_page(local_client, spy):
    for query in ("", "   "):
        response = search(local_client, query)
        assert response.status_code == 302 and response["Location"] == "/"
    assert local_client.get("/search/").status_code == 302


def test_the_nav_band_form_submits_to_search_and_keeps_the_query(local_client, spy):
    html = body(local_client.get("/all/"))
    assert '<form class="app-search" method="get" action="/search/" role="search">' in html
    assert 'name="v"' not in html
    saved(local_client)
    html = results(local_client, 'over"ride')
    assert 'id="app-q" name="q" value="over&quot;ride"' in html


def test_search_only_reads(local_client, spy):
    saved(local_client)
    assert local_client.post("/search/", {"q": "x"}).status_code in (403, 405)


# ---------------------------------------------------------------- the link pattern

# Everything that starts like a link but is not exactly one pull request's address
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
    "an inner space": "https://github.com/example-dev/Trio/pull/ 12",
    "an issue": "https://github.com/example-dev/Trio/issues/12",
    "no number": "https://github.com/example-dev/Trio/pull/",
    "a non-ASCII name": "https://github.com/é/Trio/pull/12",
    "a non-ASCII number": "https://github.com/example-dev/Trio/pull/١٢",
    "a second link": GOOD + " " + GOOD,
    "far too long": "https://github.com/example-dev/" + "x" * 400 + "/pull/12",
    "http and words": "https://the pull request I mean",
}


@pytest.mark.parametrize("link", REFUSED.values(), ids=REFUSED.keys())
def test_a_link_that_is_not_exactly_a_pull_request_is_refused_before_github_is_asked(
    local_client, use_registry, spy, link
):
    use_registry(FORKS_ON)
    results(local_client, "warm up")  # everything the page itself asks of GitHub is now saved
    spy.reset()
    saved_count = PullRequest.objects.count()
    html = results(local_client, link)
    assert "That does not look like a pull request link." in html
    assert "https://github.com/owner/repository/pull/123" in html
    assert spy.calls == []  # nothing, not even the page's own questions, let alone the link's
    assert PullRequest.objects.count() == saved_count
    assert "matching" not in html  # it was taken for a link, not searched for


@pytest.mark.parametrize("words", ["github.com/example-dev/Trio/pull/12", "the pull request"])
def test_words_that_do_not_start_like_a_link_are_a_text_search(local_client, spy, words):
    saved(local_client)
    spy.reset()
    html = results(local_client, words)
    assert "That does not look like a pull request link." not in html
    assert f"0 matching “{words}”" in html
    assert spy.count("get_pull") == 0


def test_a_link_with_spaces_around_it_is_still_that_link(local_client, spy):
    response = search(local_client, "  https://github.com/nightscout/Trio/pull/9001\n")
    assert response.status_code == 302 and response["Location"] == "/pr/nightscout/Trio/9001/"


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
    response = search(local_client, GOOD)
    assert response.status_code == 302
    assert response["Location"] == "/pr/example-dev/Trio/12/"
    pr = PullRequest.objects.get()
    assert (pr.repo, pr.number) == ("example-dev/Trio", 12)
    assert "Try a compact layout for the bolus sheet" in body(
        local_client.get(response["Location"])
    )
    # a trailing slash works the same, and another person's fork is not there
    assert search(local_client, GOOD + "/")["Location"] == "/pr/example-dev/Trio/12/"
    other = results(local_client, "https://github.com/sample-contributor/nocturne/pull/1")
    assert "was not found in sample-contributor/nocturne" in other


def test_a_pull_request_in_a_projects_own_repository_opens_too(local_client, spy):
    response = search(local_client, "https://github.com/nightscout/Trio/pull/9001")
    assert response["Location"] == "/pr/nightscout/Trio/9001/"
    response = search(local_client, "https://github.com/NIGHTSCOUT/trio/pull/9001")
    assert response["Location"] == "/pr/nightscout/Trio/9001/"  # in GitHub's case


def test_a_repository_in_no_project_is_refused_with_the_reason(local_client, spy):
    for link in (
        "https://github.com/example-dev/sample-cli-tool/pull/1",
        "https://github.com/example-org/sample-docs-site/pull/1",
    ):
        html = results(local_client, link)
        assert (
            "This repository is not part of any project here, and is not a fork of one. "
            'See <a href="/strategies/">Test strategies</a> for what is covered.'
        ) in html
    assert not PullRequest.objects.filter(number=1).exists()


def test_a_fork_of_a_project_that_takes_no_forks_is_refused_with_that_reason(
    local_client, use_gateway
):
    # shipped config: Trio takes no forks, and this fork's owner cannot use osaid-review (one
    # whose owner can opens: test_fork_by_address). "Not a fork of one" would be false here.
    use_gateway(gateway_from(with_stranger_fork(shipped_data())))
    html = results(local_client, f"https://github.com/{STRANGER_FORK}/pull/5")
    assert (
        "This is no-access-example&#x27;s fork of nightscout/Trio. Pull requests in forks of Trio "
        "are not offered" in html
    )
    assert "is not a fork of one" not in html
    assert not PullRequest.objects.filter(repository__full_name=STRANGER_FORK).exists()


def test_a_repository_osaid_review_cannot_read_gets_the_install_message(local_client, spy):
    for link in (
        "https://github.com/example-dev/private-kit/pull/1",  # private, not installed
        "https://github.com/nobody/nothing/pull/1",  # not there at all
    ):
        html = results(local_client, link)
        assert (
            "osaid-review cannot read this repository. It may be private: its owner can install "
            "osaid-review on it from GitHub, then try again."
        ) in html
        assert 'href="https://github.com/apps/osaid-review/installations/new"' in html


def test_a_missing_pull_request_and_an_outage_have_their_own_words(local_client, use_registry, spy):
    use_registry(FORKS_ON)
    assert "That pull request was not found in example-dev/Trio." in results(
        local_client, "https://github.com/example-dev/Trio/pull/999"
    )
    local_client.get("/strategies/")
    simulate_outage(True)
    html = results(local_client, "https://github.com/example-dev/Trio/pull/998")
    assert "GitHub could not be reached just now. Try again in a moment." in html


# ---------------------------------------------------------------- by number


def test_a_number_with_one_saved_pull_request_opens_it(local_client, spy):
    saved(local_client)
    for query in ("#9001", "9001", " #9001 "):
        response = search(local_client, query)
        assert response.status_code == 302, query
        assert response["Location"] == "/pr/nightscout/Trio/9001/"


def test_a_number_with_several_saved_pull_requests_lists_them(local_client, spy):
    saved(local_client)
    make_pull(repo="nightscout/nocturne", number=9001, title="A second one", author_login="x")
    html = results(local_client, "#9001")
    assert "2 matching “#9001”" in html
    assert set(numbers(html)) == {9001} and len(numbers(html)) == 2
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in html
    assert 'href="/pr/nightscout/nocturne/9001/?project=nocturne"' in html
    assert '<a href="/">Clear search</a>' in html


def test_a_number_nobody_has_matches_nothing_and_a_huge_one_is_not_a_number(local_client, spy):
    saved(local_client)
    assert "0 matching “#4242”" in results(local_client, "#4242")
    assert "0 matching “99999999999999999999”" in results(local_client, "99999999999999999999")


def test_repo_and_number_opens_the_one_saved_pull_request_of_that_number_there(local_client, spy):
    saved(local_client)
    make_pull(repo="nightscout/nocturne", number=9001, title="A second one", author_login="x")
    for query in ("Trio#9001", "trio#9001", " Trio#9001 "):
        response = search(local_client, query)
        assert response.status_code == 302, query
        assert response["Location"] == "/pr/nightscout/Trio/9001/"
    # a fork's pull request of the same number makes two to choose from
    make_pull(repo="example-dev/Trio", number=9001, title="In a fork", author_login="x")
    html = results(local_client, "Trio#9001")
    assert "2 matching “Trio#9001”" in html
    assert "In a fork" in html and "A second one" not in html
    assert "0 matching “Tri#9001”" in results(local_client, "Tri#9001")  # the whole name


def test_owner_repo_and_number_is_opened_as_its_link_would_be(local_client, spy):
    saved(local_client)
    response = search(local_client, "nightscout/Trio#9001")
    assert response.status_code == 302 and response["Location"] == "/pr/nightscout/Trio/9001/"
    # one never saved is looked up on GitHub, as a pasted link is
    response = search(local_client, "nightscout/Trio#8990")
    assert response.status_code == 302 and response["Location"] == "/pr/nightscout/Trio/8990/"
    html = results(
        local_client, "example-org/sample-docs-site#1"
    )  # and refused for the same reasons
    assert "This repository is not part of any project here, and is not a fork of one." in html


def test_the_search_box_says_what_it_takes(local_client, spy):
    html = local_client.get("/all/").content.decode()
    assert 'placeholder="Search: owner/repo#PR or GitHub link"' in html


def test_a_closed_pull_request_is_found_by_its_number(local_client, spy):
    saved(local_client)
    sync.store_pull(spy.inner.get_pull(TRIO, 8990))
    assert search(local_client, "8990")["Location"] == "/pr/nightscout/Trio/8990/"


# ---------------------------------------------------------------- by words


def test_words_match_titles_and_authors_without_regard_to_case(local_client, spy):
    saved(local_client)
    assert numbers(results(local_client, "OVERRIDE name")) == [9001]
    assert numbers(results(local_client, "live ACTIVITY")) == [9001]
    by_author = results(local_client, "Sample-Contributor")
    assert numbers(by_author) == [9020, 9002]  # most recently updated first
    assert "2 matching “Sample-Contributor”" in by_author
    assert "0 matching “nothing like this”" in results(local_client, "nothing like this")
    # a name that is only part of one
    assert 9004 in numbers(results(local_client, "example"))


def test_open_ones_come_first_and_closed_and_merged_ones_are_tagged(local_client, spy):
    saved(local_client)
    sync.store_pull(spy.inner.get_pull(TRIO, 8990))  # merged: "...label truncation in the settings"
    PullRequest.objects.filter(number=9003).update(state="closed")
    html = results(local_client, "settings")
    assert numbers(html) == [9004, 8990]
    assert '<span class="tag">Merged</span>' in row(html, 8990)
    assert "Test</a>" not in row(html, 8990)  # nothing to start on a finished one
    assert "Merged" not in row(html, 9004) and "Closed" not in row(html, 9004)
    html = results(local_client, "complication")
    assert '<span class="tag">Closed</span>' in row(html, 9003)
    assert "Needs a test</span>" not in row(html, 9003)


def test_results_look_like_the_lists(local_client, use_registry, spy):
    use_registry(WITH_ALL_STRATEGIES)
    saved(local_client)
    html = results(local_client, "override")
    assert '<h1 class="m-h1">Search</h1>' in html and "<title>Search · osaid-review</title>" in html
    first = row(html, 9001)
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in first
    assert "Test</a>" not in first
    assert "Checks passed" in first and "Approved" in first
    assert "Needs a test" not in first
    assert "1 matching “override”" in html


def test_a_result_in_a_repository_no_project_lists_has_no_test_button(
    local_client, use_registry, spy
):
    use_registry(FORKS_ON)
    search(local_client, GOOD)  # saves the pull request in the fork
    use_registry(WITH_ALL_STRATEGIES.replace("forks = true", "forks = false"))
    Repository.objects.update(resolved_at=None)
    html = results(local_client, "compact layout")
    first = row(html, 12)
    assert "Test</a>" not in first and "View only" not in first and "No test set up" not in first


def test_a_result_still_shows_when_github_cannot_say_which_project_it_is_in(
    local_client, use_registry, spy
):
    use_registry(FORKS_ON)
    search(local_client, GOOD)
    Repository.objects.update(resolved_at=None)
    simulate_outage(True)
    html = results(local_client, "compact layout")
    assert "Try a compact layout for the bolus sheet" in html


def test_words_from_outside_are_escaped_in_the_rows_and_the_count(local_client, use_gateway):
    data = shipped_data()
    data["pulls"].append(
        {
            "repo": "nightscout/nocturne",
            "number": 9100,
            "title": "<script>alert('t')</script> in a title",
            "author": "<img src=x onerror=alert(1)>",
        }
    )
    use_gateway(gateway_from(data))
    saved(local_client)
    html = results(local_client, "<script>alert('t')</script>")
    assert "<script>alert" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(&#x27;t&#x27;)&lt;/script&gt; in a title" in html
    assert "1 matching “&lt;script&gt;alert(&#x27;t&#x27;)&lt;/script&gt;”" in html
    by_author = results(local_client, "<img src=x")
    assert "<img src=x" not in by_author
    assert "&lt;img src=x onerror=alert(1)&gt;" in by_author


def test_a_result_in_two_projects_shows_each_name_and_result_on_one_line(
    local_client, use_registry, spy
):
    use_registry(WITH_ALL_STRATEGIES)
    saved(local_client)
    kit = row(results(local_client, "Settings screen"), 9004)
    for name in ("Trio", "Loop"):
        line = (
            f'<span class="cell-project">{name}</span>'
            '<span class="pr-line"><span class="muted">Not tested</span>'
        )
        assert line in kit
    assert 'class="cell-project"' not in row(results(local_client, "override"), 9001)


def test_at_most_a_hundred_results_are_shown(local_client, spy):
    saved(local_client)
    for number in range(500, 605):
        make_pull(repo=TRIO, number=number, title=f"Bulk change {number}")
    html = results(local_client, "bulk change")
    assert len(numbers(html)) == 100
    assert "100+ matching “bulk change”" in html
    assert "Bulk change" in html
    few = results(local_client, "Bulk change 50")
    assert "matching “Bulk change 50”" in few and "100+" not in few
