"""GitHub's addresses on this server (pulls.github_paths): github.com swapped for the app's name
lands on the same pull request, tab or list."""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver

from github.fixtures import simulate_outage
from pulls.github_paths import RESERVED, tab_for
from pulls.models import PullRequest
from tests.pulls_helpers import (
    FORKS_ON,
    STRANGER_FORK,
    Spy,
    body,
    gateway_from,
    shipped_data,
    with_stranger_fork,
)

TRIO_PR = "/pr/nightscout/Trio/9001/"


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(gateway_from(shipped_data())))


def goes(client, path, **query):
    response = client.get(path, query)
    assert response.status_code == 302, (path, response.status_code)
    return response["Location"]


# ---------------------------------------------------------------- a pull request and its tabs


@pytest.mark.parametrize(
    ("suffix", "tab"),
    [
        ("", ""),
        ("/", ""),
        ("/files", "files/"),
        ("/files/", "files/"),
        ("/changes", "files/"),  # GitHub's newer name for the files tab
        ("/commits", "commits/"),
        ("/commits/", "commits/"),
        ("/checks", "checks/"),
        ("/commits/ABCDEF1234567", "commits/abcdef1234567/"),
        ("/commits/" + "a" * 40 + "/", "commits/" + "a" * 40 + "/"),
        ("/commits/not-a-sha", "commits/"),
        ("/files/abc123..def456", "files/"),
        ("/issues", ""),  # a word GitHub may add: the overview
        ("/conversation", ""),
    ],
)
def test_a_pull_requests_address_and_each_tab_go_to_the_apps(local_client, spy, suffix, tab):
    assert goes(local_client, "/nightscout/Trio/pull/9001" + suffix) == TRIO_PR + tab


def test_names_are_matched_without_regard_to_case_and_redirected_to_githubs(local_client, spy):
    assert goes(local_client, "/NIGHTSCOUT/trio/pull/9001/files") == TRIO_PR + "files/"


def test_the_landing_page_is_the_pull_request(local_client, spy):
    location = goes(local_client, "/nightscout/Trio/pull/9001/checks")
    assert local_client.get(location).status_code == 200


def test_a_pull_request_in_a_fork_opens_through_its_project_and_is_saved(
    local_client, use_registry, spy
):
    use_registry(FORKS_ON)
    assert goes(local_client, "/example-dev/Trio/pull/12/commits") == (
        "/pr/example-dev/Trio/12/commits/"
    )
    assert PullRequest.objects.filter(repository__full_name="example-dev/Trio", number=12).exists()


def test_a_query_string_on_a_pull_request_is_left_behind(local_client, spy):
    assert goes(local_client, "/nightscout/Trio/pull/9001/files", diff="split") == (
        TRIO_PR + "files/"
    )


def test_the_tab_words_map_as_documented():
    assert tab_for("") == "" and tab_for("/") == ""
    assert tab_for("/changes/") == "files/"
    assert tab_for("/commits/1234567") == "commits/1234567/"
    assert tab_for("/commits/123456") == "commits/"  # too short for a commit


# ---------------------------------------------------------------- what cannot be shown here


def test_a_repository_in_no_project_is_a_404_with_the_reason_and_githubs_link(local_client, spy):
    response = local_client.get("/example-dev/sample-cli-tool/pull/1/files")
    assert response.status_code == 404
    html = body(response)
    assert "This repository is not part of any project here, and is not a fork of one." in html
    assert 'href="https://github.com/example-dev/sample-cli-tool/pull/1/files"' in html
    assert not PullRequest.objects.filter(number=1).exists()


def test_a_fork_of_a_project_that_takes_no_forks_says_so(local_client, use_gateway):
    # its owner cannot use osaid-review (one whose owner can opens: test_fork_by_address)
    use_gateway(gateway_from(with_stranger_fork(shipped_data())))
    response = local_client.get(f"/{STRANGER_FORK}/pull/5")
    assert response.status_code == 404
    assert "Pull requests in forks of Trio are not offered" in body(response)


def test_a_repository_the_app_cannot_read_is_a_404_with_the_install_link(local_client, spy):
    for path in ("/example-dev/private-kit/pull/1", "/nobody/nothing/pull/1"):
        response = local_client.get(path)
        assert response.status_code == 404, path
        html = body(response)
        assert "osaid-review cannot read this repository." in html
        assert 'href="https://github.com/apps/osaid-review/installations/new"' in html
        assert f'href="https://github.com{path}"' in html


def test_a_missing_pull_request_is_a_404_and_an_outage_a_503(local_client, use_registry, spy):
    use_registry(FORKS_ON)
    response = local_client.get("/example-dev/Trio/pull/999")
    assert response.status_code == 404
    assert "That pull request was not found in example-dev/Trio." in body(response)
    local_client.get("/strategies/")
    simulate_outage(True)
    response = local_client.get("/example-dev/Trio/pull/998")
    assert response.status_code == 503
    assert "GitHub could not be reached just now" in body(response)


def test_only_reading_is_allowed(local_client, spy):
    assert local_client.post("/nightscout/Trio/pull/9001").status_code in (403, 405)
    assert local_client.post("/nightscout/Trio/pulls").status_code in (403, 405)


# ---------------------------------------------------------------- a repository's list


@pytest.mark.parametrize("path", ["/nightscout/Trio/pulls", "/nightscout/Trio/pulls/"])
def test_a_repositorys_pull_requests_are_every_projects_list_narrowed_to_it(
    local_client, spy, path
):
    assert goes(local_client, path) == "/all/?repo=nightscout%2FTrio"


@pytest.mark.parametrize("path", ["/nightscout/Trio", "/nightscout/Trio/", "/NightScout/TRIO"])
def test_a_repositorys_own_address_is_its_list_too(local_client, spy, path):
    assert goes(local_client, path) == "/all/?repo=nightscout%2FTrio"


def test_the_list_lands_narrowed(local_client, spy):
    html = body(local_client.get(goes(local_client, "/nightscout/Trio/pulls")))
    assert 'value="nightscout/Trio" title="nightscout/Trio" selected' in html


def test_githubs_list_search_words_become_the_lists_filters(local_client, spy):
    login = local_client.get("/").wsgi_request.user.get_username()
    q = f"is:pr is:open author:{login.upper()} draft:false sort:updated-asc label:bug"
    location = goes(local_client, "/nightscout/Trio/pulls", q=q)
    assert location == "/all/?repo=nightscout%2FTrio&mine=1&hide_drafts=1&sort=updated&dir=asc"
    assert goes(local_client, "/nightscout/Trio/pulls", q="author:@me") == (
        "/all/?repo=nightscout%2FTrio&mine=1"
    )
    # someone else's pull requests: not a filter the list has, so the whole list
    assert goes(local_client, "/nightscout/Trio/pulls", q="author:someone-else") == (
        "/all/?repo=nightscout%2FTrio"
    )
    # the app's own filters ride along
    assert goes(local_client, "/nightscout/Trio", needs="1", page="2") == (
        "/all/?repo=nightscout%2FTrio&needs=1"
    )


def test_a_repository_no_project_lists_is_a_404_with_githubs_link(local_client, spy):
    response = local_client.get("/example-dev/sample-cli-tool/pulls")
    assert response.status_code == 404
    html = body(response)
    assert "No project here lists example-dev/sample-cli-tool" in html
    assert 'href="https://github.com/example-dev/sample-cli-tool/pulls"' in html


# ---------------------------------------------------------------- the app's own routes win


def _first_segments(patterns, prefix="") -> set[str]:
    found = set()
    for entry in patterns:
        text = prefix + str(entry.pattern).removeprefix("^")
        if isinstance(entry, URLResolver):
            if "github_paths" in getattr(entry.urlconf_module, "__name__", ""):
                continue
            if text in ("", "^"):
                found |= _first_segments(entry.url_patterns, "")
                continue
        if isinstance(entry, URLPattern | URLResolver):
            first = text.split("/")[0]
            if first and not any(c in first for c in "(<[\\$^"):
                found.add(first.lower())
    return found


def test_every_top_level_route_of_the_app_is_reserved():
    used = _first_segments(get_resolver().url_patterns)
    assert {"pr", "runs", "accounts", "strategies", "healthz", "search", "media"} <= used
    assert used <= RESERVED, f"reserve these in pulls.github_paths.RESERVED: {used - RESERVED}"


def test_the_work_in_progress_and_commonly_asked_names_are_reserved_too():
    assert {"api", "tokens", "mcp", "oauth", ".well-known", "admin", "static", "login"} <= RESERVED


@pytest.mark.parametrize(
    "path",
    [
        "/runs/5/pull/1",
        "/pr/nightscout/Trio",  # would be a repository were "pr" not reserved
        "/api/x/y",
        "/API/x/pulls",
        "/accounts/x/pull/1",
        "/strategies/x",
        "/static/x/pulls",
        "/mcp/x",
        "/tokens/x/pull/3",
        "/admin/x",
    ],
)
def test_a_reserved_first_segment_is_never_taken_for_an_owner(local_client, spy, path):
    response = local_client.get(path)
    assert response.status_code == 404, path
    assert "github.com" not in response.get("Location", "")


def test_a_reserved_name_without_its_slash_still_gets_one(local_client, spy):
    # /runs/5 resolves nowhere, so Django adds the slash: the repository route must not take it
    assert local_client.get("/runs/5")["Location"] == "/runs/5/"
    assert local_client.get("/strategies")["Location"] == "/strategies/"


def test_the_apps_own_pages_are_unchanged(local_client, spy):
    for path in ("/", "/all/", "/runs/", "/strategies/", TRIO_PR):
        assert local_client.get(path).status_code == 200, path


@pytest.mark.parametrize(
    "path",
    [
        "/-dash/repo/pull/1",  # an account cannot start with a hyphen
        "/owner/../pull/1",
        "/" + "a" * 40 + "/repo/pull/1",  # an account is at most 39 characters
        "/owner/repo/pull/12abc",
        "/owner/repo/pull/",
        "/owner/repo/issues/1",
    ],
)
def test_addresses_that_are_not_githubs_names_are_plain_404s(local_client, spy, path):
    assert local_client.get(path).status_code == 404
    # only the sign-in gate and the sign-in's check of private repositories (accounts.repo_readers)
    sign_in = ("team_membership", "repo_permission", "answers_permission", "visibility")
    asked = [call for call in spy.calls if call[0] not in sign_in]
    assert asked == []  # nothing about the address was asked of GitHub


# ---------------------------------------------------------------- signed out


def test_a_signed_out_person_signs_in_then_lands_on_the_pull_request(client):
    response = client.get("/nightscout/Trio/pull/9001/files")
    assert response.status_code == 302
    assert response["Location"] == (
        "/accounts/login/?next=%2Fnightscout%2FTrio%2Fpull%2F9001%2Ffiles"
    )
