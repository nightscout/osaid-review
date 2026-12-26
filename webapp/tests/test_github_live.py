"""The live gateway, against canned HTTP (the `responses` library): no real network."""

import base64
import contextlib
import io
import json
import logging
import threading
from datetime import UTC, datetime

import pytest
import requests
import responses

from github import (
    CannotCheck,
    GitHubUnavailable,
    NotFound,
    get_gateway,
)
from github.fixtures import FixtureGateway
from github.live import LiveGateway

API = "https://api.github.com"
TOKEN = "ghp_SECRETSECRETSECRET1234567890"


@pytest.fixture
def gw(settings) -> LiveGateway:
    """The gateway as live-read local mode uses it: one personal token for everything."""
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = TOKEN
    return LiveGateway()


@pytest.fixture(autouse=True)
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def repo_json(full_name="nightscout/Trio", **extra):
    owner = full_name.split("/")[0]
    return {
        "full_name": full_name,
        "private": False,
        "fork": False,
        "default_branch": "dev",
        "html_url": f"https://github.com/{full_name}",
        "owner": {"login": owner},
        **extra,
    }


def pull_json(number=7, **extra):
    row = {
        "number": number,
        "title": "Add a thing",
        "body": None,
        "user": {"login": "example-dev"},
        "author_association": "FIRST_TIME_CONTRIBUTOR",
        "draft": True,
        "head": {
            "ref": "thing",
            "sha": "a" * 40,
            "repo": {"full_name": "example-dev/Trio"},
        },
        "base": {"ref": "dev", "repo": {"full_name": "nightscout/Trio"}},
        "labels": [{"name": "bug"}, {"name": "ui"}],
        "updated_at": "2026-11-20T10:30:00Z",
        "html_url": f"https://github.com/nightscout/Trio/pull/{number}",
        "state": "open",
        "merged_at": None,
    }
    row.update(extra)
    return row


# ---- who a pull request is assigned to


def test_a_pull_request_says_who_it_is_assigned_to(gw, mocked):
    people = [{"login": "example-dev"}, {"login": "another-example"}, None, {"login": None}]
    mocked.get(f"{API}/repos/nightscout/Trio/pulls/9", json=pull_json(9, assignees=people))
    assert gw.get_pull("nightscout/Trio", 9).assignees == ("example-dev", "another-example")
    mocked.get(f"{API}/repos/nightscout/Trio/pulls/8", json=pull_json(8))
    assert gw.get_pull("nightscout/Trio", 8).assignees == ()


def test_the_people_a_repository_can_assign_come_from_every_page(gw, mocked):
    path = f"{API}/repos/nightscout/Trio/assignees"
    mocked.get(
        path,
        json=[{"login": "example-dev"}],
        headers={"Link": f'<{path}?per_page=100&page=2>; rel="next"'},
    )
    mocked.get(path, json=[{"login": "another-example"}, {"login": "example-dev"}])
    assert gw.assignable("nightscout/Trio") == ["example-dev", "another-example"]


def test_the_people_a_repository_can_assign_when_github_will_not_say(gw, mocked):
    mocked.get(f"{API}/repos/a/b/assignees", status=404)
    with pytest.raises(NotFound):
        gw.assignable("a/b")
    mocked.get(f"{API}/repos/a/c/assignees", json={"message": "no"})
    with pytest.raises(GitHubUnavailable):
        gw.assignable("a/c")


# ---- get_repo


def test_get_repo_maps_the_fields(gw, mocked):
    mocked.get(
        f"{API}/repos/nightscout/trio",
        json=repo_json(
            fork=True, private=True, parent={"full_name": "LoopKit/Loop"}, default_branch="main"
        ),
    )
    repo = gw.get_repo("nightscout/trio")
    assert (repo.full_name, repo.private, repo.fork, repo.parent) == (
        "nightscout/Trio",
        True,
        True,
        "LoopKit/Loop",
    )
    assert (repo.default_branch, repo.owner) == ("main", "nightscout")
    assert repo.html_url == "https://github.com/nightscout/Trio"


def test_requests_carry_the_headers_and_the_token(gw, mocked):
    mocked.get(f"{API}/repos/nightscout/Trio", json=repo_json())
    gw.get_repo("nightscout/Trio")
    sent = mocked.calls[0].request
    assert sent.headers["Accept"] == "application/vnd.github+json"
    assert sent.headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert sent.headers["User-Agent"] == "osaid-review"
    assert sent.headers["Authorization"] == f"Bearer {TOKEN}"
    assert mocked.calls[0].request.req_kwargs["timeout"] == (5, 15)


def test_no_token_sends_no_credentials(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = ""
    mocked.get(f"{API}/repos/nightscout/Trio", json=repo_json())
    LiveGateway().get_repo("nightscout/Trio")
    assert "Authorization" not in mocked.calls[0].request.headers


def test_a_missing_repository_is_not_found(gw, mocked):
    mocked.get(f"{API}/repos/nobody/nothing", status=404, json={"message": "Not Found"})
    with pytest.raises(NotFound):
        gw.get_repo("nobody/nothing")


def test_a_renamed_repository_is_followed_on_the_api_only(gw, mocked):
    mocked.get(
        f"{API}/repos/old/name",
        status=301,
        headers={"Location": f"{API}/repositories/42"},
    )
    mocked.get(f"{API}/repositories/42", json=repo_json("new/name"))
    assert gw.get_repo("old/name").full_name == "new/name"


def test_a_repository_read_says_githubs_id_for_it(gw, mocked):
    mocked.get(f"{API}/repos/nightscout/Trio", json=repo_json(id=1234567))
    assert gw.get_repo("nightscout/Trio").github_id == 1234567
    mocked.get(f"{API}/repos/a/b", json=repo_json("a/b", id="1234567"))  # not a number: unknown
    assert gw.get_repo("a/b").github_id is None


def test_a_renamed_repository_read_names_it_now_with_its_id(gw, mocked):
    mocked.get(
        f"{API}/repos/old/name",
        status=301,
        headers={"Location": f"{API}/repositories/42"},
    )
    mocked.get(f"{API}/repositories/42", json=repo_json("new/name", id=42))
    repo = gw.get_repo("old/name")
    assert (repo.full_name, repo.github_id) == ("new/name", 42)
    assert len(mocked.calls) == 2  # the redirect and its answer: nothing else asked


def test_a_redirect_to_another_host_is_refused(gw, mocked):
    mocked.get(f"{API}/repos/a/b", status=301, headers={"Location": "https://evil.example/steal"})
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")
    assert [c.request.url for c in mocked.calls] == [f"{API}/repos/a/b"]


@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_server_error_is_unavailable(gw, mocked, status):
    mocked.get(f"{API}/repos/a/b", status=status)
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")


@pytest.mark.parametrize(
    "error", [requests.ConnectionError("boom"), requests.Timeout("slow")], ids=["conn", "timeout"]
)
def test_a_connection_failure_or_timeout_is_unavailable(gw, mocked, error):
    mocked.get(f"{API}/repos/a/b", body=error)
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")


def test_a_rejected_token_is_unavailable_not_not_found(gw, mocked):
    mocked.get(f"{API}/repos/a/b", status=401)
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1700000000"}),
        (403, {"Retry-After": "60"}),
        (429, {"Retry-After": "60"}),
        (429, {}),
    ],
)
def test_a_rate_limit_is_unavailable_with_no_retry(gw, mocked, status, headers):
    mocked.get(f"{API}/repos/a/b", status=status, headers=headers)
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")
    assert len(mocked.calls) == 1


def test_another_403_is_not_found(gw, mocked):
    mocked.get(f"{API}/repos/a/b", status=403, headers={"X-RateLimit-Remaining": "4000"})
    with pytest.raises(NotFound):
        gw.get_repo("a/b")


def test_a_reply_in_the_wrong_shape_is_unavailable(gw, mocked):
    mocked.get(f"{API}/repos/a/b", json={"surprise": True})
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("a/b")
    mocked.get(f"{API}/repos/c/d", body="<html>")
    with pytest.raises(GitHubUnavailable):
        gw.get_repo("c/d")


# ---- read_file


def test_read_file_decodes_base64(gw, mocked):
    text = '[submodule "x"]\n\turl = https://github.com/loopandlearn/x.git\n'
    encoded = base64.encodebytes(text.encode()).decode()  # GitHub wraps lines at 60
    mocked.get(
        f"{API}/repos/nightscout/Trio/contents/.gitmodules",
        json={"type": "file", "encoding": "base64", "content": encoded},
    )
    assert gw.read_file("nightscout/Trio", ".gitmodules", "dev") == text
    assert mocked.calls[0].request.url.endswith("/contents/.gitmodules?ref=dev")


def test_read_file_without_a_file_is_none(gw, mocked):
    mocked.get(f"{API}/repos/a/b/contents/.gitmodules", status=404)
    assert gw.read_file("a/b", ".gitmodules", "main") is None
    mocked.get(f"{API}/repos/a/b/contents/dir", json=[{"type": "file"}])
    assert gw.read_file("a/b", "dir", "main") is None
    mocked.get(f"{API}/repos/a/b/contents/sub", json={"type": "submodule"})
    assert gw.read_file("a/b", "sub", "main") is None


def test_read_file_encodes_the_ref_and_asks_for_raw_when_too_large(gw, mocked):
    mocked.get(
        f"{API}/repos/a/b/contents/big.txt",
        match=[responses.matchers.header_matcher({"Accept": "application/vnd.github+json"})],
        json={"type": "file", "encoding": "none", "content": ""},
    )
    mocked.get(
        f"{API}/repos/a/b/contents/big.txt",
        match=[responses.matchers.header_matcher({"Accept": "application/vnd.github.raw+json"})],
        body="the raw text",
    )
    assert gw.read_file("a/b", "big.txt", "feature/x&y=1") == "the raw text"
    assert "ref=feature%2Fx%26y%3D1" in mocked.calls[0].request.url


# ---- list_open_pulls, get_pull


def test_list_open_pulls_maps_every_field(gw, mocked):
    mocked.get(
        f"{API}/repos/nightscout/Trio/pulls",
        json=[pull_json(7), pull_json(8, head={"ref": "r", "sha": "b" * 40, "repo": None})],
        headers={"ETag": 'W/"abc"'},
    )
    page = gw.list_open_pulls("nightscout/Trio", None)
    assert page.etag == 'W/"abc"'
    first, second = page.pulls
    assert first.repo == "nightscout/Trio"
    assert (first.number, first.title, first.body) == (7, "Add a thing", "")
    assert (first.author_login, first.author_association) == (
        "example-dev",
        "FIRST_TIME_CONTRIBUTOR",
    )
    assert first.draft is True
    assert (first.head_ref, first.head_sha, first.head_repo) == (
        "thing",
        "a" * 40,
        "example-dev/Trio",
    )
    assert first.base_ref == "dev"
    assert first.labels == ("bug", "ui")
    assert first.updated_at == datetime(2026, 11, 20, 10, 30, tzinfo=UTC)
    assert first.updated_at.tzinfo is not None
    assert first.html_url.endswith("/pull/7")
    assert (first.state, first.merged) == ("open", False)
    assert second.head_repo is None
    url = mocked.calls[0].request.url
    assert "state=open" in url
    assert "sort=updated" in url
    assert "direction=desc" in url
    assert "per_page=100" in url
    assert "If-None-Match" not in mocked.calls[0].request.headers


def test_each_listed_pull_request_says_its_repositorys_id(gw, mocked):
    base = {"ref": "dev", "repo": {"full_name": "nightscout/Trio", "id": 1234567}}
    mocked.get(f"{API}/repos/nightscout/Trio/pulls", json=[pull_json(7, base=base), pull_json(8)])
    first, second = gw.list_open_pulls("nightscout/Trio", None).pulls
    assert (first.repo, first.repo_id) == ("nightscout/Trio", 1234567)
    assert second.repo_id is None  # GitHub did not say


def test_a_renamed_repositorys_list_comes_under_its_new_name_with_its_id(gw, mocked):
    """GitHub answers a renamed repository's old address with a redirect to its id: the pull
    requests then name the repository as it is called now."""
    mocked.get(
        f"{API}/repos/old/name/pulls",
        status=301,
        headers={"Location": f"{API}/repositories/42/pulls?state=open&per_page=100"},
    )
    base = {"ref": "main", "repo": {"full_name": "new/name", "id": 42}}
    mocked.get(f"{API}/repositories/42/pulls", json=[pull_json(3, base=base)])
    [pull] = gw.list_open_pulls("old/name", None).pulls
    assert (pull.repo, pull.repo_id, pull.number) == ("new/name", 42, 3)
    assert len(mocked.calls) == 2


def test_a_pull_request_read_says_its_repositorys_id(gw, mocked):
    base = {"ref": "dev", "repo": {"full_name": "nightscout/Trio", "id": 1234567}}
    mocked.get(f"{API}/repos/nightscout/Trio/pulls/9", json=pull_json(9, base=base))
    assert gw.get_pull("nightscout/Trio", 9).repo_id == 1234567
    # with no base repository named, the name asked stands, and no id goes with it
    mocked.get(f"{API}/repos/a/b/pulls/1", json=pull_json(1, base={"ref": "main", "repo": None}))
    pull = gw.get_pull("a/b", 1)
    assert (pull.repo, pull.repo_id) == ("a/b", None)


def test_list_open_pulls_sends_the_etag_and_understands_not_modified(gw, mocked):
    mocked.get(f"{API}/repos/a/b/pulls", status=304)
    page = gw.list_open_pulls("a/b", 'W/"abc"')
    assert page.pulls is None
    assert page.etag == 'W/"abc"'
    assert mocked.calls[0].request.headers["If-None-Match"] == 'W/"abc"'


def test_list_open_pulls_errors(gw, mocked):
    mocked.get(f"{API}/repos/a/b/pulls", status=404)
    with pytest.raises(NotFound):
        gw.list_open_pulls("a/b", None)
    mocked.get(f"{API}/repos/a/c/pulls", status=500)
    with pytest.raises(GitHubUnavailable):
        gw.list_open_pulls("a/c", None)


def link(path, page, rel="next", host="api.github.com"):
    return f'<https://{host}{path}?state=open&per_page=100&page={page}>; rel="{rel}"'


def test_list_open_pulls_follows_next_links_and_keeps_the_first_etag(gw, mocked):
    path = "/repos/a/b/pulls"
    mocked.get(
        f"{API}{path}",
        match=[
            responses.matchers.query_param_matcher(
                {"state": "open", "sort": "updated", "direction": "desc", "per_page": "100"}
            )
        ],
        json=[pull_json(1), pull_json(2)],
        headers={"ETag": 'W/"first"', "Link": link(path, 2)},
    )
    mocked.get(
        f"{API}{path}",
        match=[
            responses.matchers.query_param_matcher(
                {"state": "open", "per_page": "100", "page": "2"}
            )
        ],
        json=[pull_json(2), pull_json(3)],  # 2 moved down a page: repeated
        headers={"ETag": 'W/"second"'},
    )
    page = gw.list_open_pulls("a/b", 'W/"old"')
    assert [p.number for p in page.pulls] == [1, 2, 3]
    assert page.etag == 'W/"first"'
    assert page.complete is True
    assert mocked.calls[0].request.headers["If-None-Match"] == 'W/"old"'
    assert "If-None-Match" not in mocked.calls[1].request.headers
    assert mocked.calls[1].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_list_open_pulls_stops_at_the_page_cap_and_says_incomplete(gw, mocked):
    path = "/repos/a/b/pulls"
    for number in range(1, 8):
        mocked.get(
            f"{API}{path}",
            match=[
                responses.matchers.query_param_matcher(
                    {"state": "open", "per_page": "100", "page": str(number)}, strict_match=False
                )
            ],
            json=[pull_json(number)],
            headers={"Link": link(path, number + 1)},
        )
    mocked.get(
        f"{API}{path}",
        match=[responses.matchers.query_param_matcher({"sort": "updated"}, strict_match=False)],
        json=[pull_json(100)],
        headers={"Link": link(path, 2)},
    )
    page = gw.list_open_pulls("a/b", None)
    assert page.complete is False
    assert len(mocked.calls) == 5
    assert [p.number for p in page.pulls] == [100, 2, 3, 4, 5]


def test_a_later_page_that_will_not_load_makes_the_list_incomplete(gw, mocked):
    path = "/repos/a/b/pulls"
    mocked.get(f"{API}{path}", json=[pull_json(1)], headers={"Link": link(path, 2)})
    mocked.get(f"{API}{path}?state=open&per_page=100&page=2", status=404)
    page = gw.list_open_pulls("a/b", None)
    assert [p.number for p in page.pulls] == [1]
    assert page.complete is False


def test_a_next_link_to_another_host_is_refused(gw, mocked):
    path = "/repos/a/b/pulls"
    mocked.get(
        f"{API}{path}",
        json=[pull_json(1)],
        headers={"Link": link(path, 2, host="evil.example")},
    )
    with pytest.raises(GitHubUnavailable):
        gw.list_open_pulls("a/b", None)
    assert len(mocked.calls) == 1


def test_a_next_link_by_repository_id_is_followed_on_our_own_path(gw, mocked):
    """GitHub links later pages as /repositories/<id>/...: the same list, so its page number is
    taken and the request goes to the path we built."""
    path = "/repos/a/b/pulls"
    mocked.get(
        f"{API}{path}",
        match=[responses.matchers.query_param_matcher({"sort": "updated"}, strict_match=False)],
        json=[pull_json(1)],
        headers={"Link": link("/repositories/123456/pulls", 2)},
    )
    mocked.get(
        f"{API}{path}",
        match=[responses.matchers.query_param_matcher({"page": "2"}, strict_match=False)],
        json=[pull_json(2)],
    )
    page = gw.list_open_pulls("a/b", None)
    assert [p.number for p in page.pulls] == [1, 2]
    assert page.complete is True


@pytest.mark.parametrize(
    "target",
    ["/repositories/123456/issues", "/repositories/123456", "/repositories/x/pulls", "/user/repos"],
)
def test_a_next_link_by_id_to_another_list_is_refused(gw, mocked, target):
    path = "/repos/a/b/pulls"
    mocked.get(f"{API}{path}", json=[pull_json(1)], headers={"Link": link(target, 2)})
    with pytest.raises(GitHubUnavailable):
        gw.list_open_pulls("a/b", None)
    assert len(mocked.calls) == 1


def test_not_modified_on_the_first_page_stops_there(gw, mocked):
    mocked.get(f"{API}/repos/a/b/pulls", status=304)
    page = gw.list_open_pulls("a/b", 'W/"x"')
    assert (page.pulls, page.complete, len(mocked.calls)) == (None, True, 1)


def test_get_pull_reads_state_and_merged(gw, mocked):
    mocked.get(
        f"{API}/repos/nightscout/Trio/pulls/9",
        json=pull_json(9, state="closed", merged=True, merged_at="2026-11-21T00:00:00Z"),
    )
    pull = gw.get_pull("nightscout/Trio", 9)
    assert (pull.number, pull.state, pull.merged) == (9, "closed", True)
    mocked.get(f"{API}/repos/nightscout/Trio/pulls/10", json=pull_json(10, state="closed"))
    assert gw.get_pull("nightscout/Trio", 10).merged is False
    mocked.get(f"{API}/repos/nightscout/Trio/pulls/11", status=404)
    with pytest.raises(NotFound):
        gw.get_pull("nightscout/Trio", 11)


def test_a_deleted_author_is_ghost(gw, mocked):
    mocked.get(f"{API}/repos/a/b/pulls/1", json=pull_json(1, user=None))
    assert gw.get_pull("a/b", 1).author_login == "ghost"


# ---- user_forks


def fork_node(name, parent="LoopKit/Loop", private=False):
    return {
        "nameWithOwner": name,
        "isPrivate": private,
        "isFork": True,
        "url": f"https://github.com/{name}",
        "defaultBranchRef": {"name": "main"},
        "parent": {"nameWithOwner": parent},
        "owner": {"login": name.split("/")[0]},
    }


def test_user_forks_by_graphql(gw, mocked):
    nodes = [fork_node("example-dev/Loop"), fork_node("example-dev/Secret", private=True)]
    mocked.post(
        f"{API}/graphql",
        json={"data": {"viewer": {"login": "example-dev", "repositories": {"nodes": nodes}}}},
    )
    forks = gw.user_forks("whoever-is-signed-in", None)
    assert [(f.full_name, f.parent, f.private, f.fork) for f in forks] == [
        ("example-dev/Loop", "LoopKit/Loop", False, True),
        ("example-dev/Secret", "LoopKit/Loop", True, True),
    ]
    assert forks[0].default_branch == "main"
    assert forks[0].owner == "example-dev"
    assert len(mocked.calls) == 1
    assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_the_forks_query_says_each_forks_id(gw, mocked):
    nodes = [{**fork_node("example-dev/Loop"), "databaseId": 7654321}, fork_node("example-dev/X")]
    mocked.post(
        f"{API}/graphql",
        json={"data": {"viewer": {"login": "example-dev", "repositories": {"nodes": nodes}}}},
    )
    forks = gw.user_forks("whoever-is-signed-in", None)
    assert [f.github_id for f in forks] == [7654321, None]
    assert "databaseId" in json.loads(mocked.calls[0].request.body)["query"]
    assert len(mocked.calls) == 1


def test_user_forks_uses_the_given_token_in_place_of_the_personal_one(gw, mocked):
    mocked.post(
        f"{API}/graphql",
        json={"data": {"viewer": {"repositories": {"nodes": [fork_node("a/b")]}}}},
    )
    gw.user_forks("a", "ghu_theirs")
    assert mocked.calls[0].request.headers["Authorization"] == "Bearer ghu_theirs"


def test_the_forks_query_names_each_forks_parents_as_far_up_as_resolution_walks(gw, mocked):
    from pulls.membership import MAX_STEPS

    deep = fork_node("example-dev/Deep")
    deep["parent"] = {
        "nameWithOwner": "middle/Loop",
        "parent": {"nameWithOwner": "LoopKit/Loop", "parent": {"nameWithOwner": "top/Loop"}},
    }
    hidden = fork_node("example-dev/Hidden")
    hidden["parent"] = {"nameWithOwner": "middle/Kit", "parent": None}  # not visible above
    odd = fork_node("example-dev/Odd")
    odd["parent"] = {"nameWithOwner": "middle/Odd", "parent": {"nameWithOwner": "not a name"}}
    orphan = fork_node("example-dev/Orphan")
    orphan["parent"] = None
    mocked.post(
        f"{API}/graphql",
        json={"data": {"viewer": {"repositories": {"nodes": [deep, hidden, odd, orphan]}}}},
    )
    forks = gw.user_forks("x", None)
    assert [(f.parent, f.parents) for f in forks] == [
        ("middle/Loop", ("middle/Loop", "LoopKit/Loop", "top/Loop")),
        ("middle/Kit", ("middle/Kit",)),
        ("middle/Odd", ("middle/Odd",)),
        (None, ()),
    ]
    assert len(mocked.calls) == 1
    query = json.loads(mocked.calls[0].request.body)["query"]
    assert query.count("parent {") == MAX_STEPS == 3


def test_forks_found_without_graphql_leave_their_parents_to_be_asked(gw, mocked):
    mocked.post(f"{API}/graphql", status=502)
    rest_fallback(mocked)
    forks = gw.user_forks("x", None)
    assert [(f.full_name, f.parent, f.parents) for f in forks] == [
        ("example-dev/Loop", "LoopKit/Loop", None)
    ]


def test_the_forks_query_orders_by_the_latest_push(gw, mocked):
    mocked.post(
        f"{API}/graphql",
        json={"data": {"viewer": {"repositories": {"nodes": [fork_node("a/b")]}}}},
    )
    gw.user_forks("x", None)
    query = json.loads(mocked.calls[0].request.body)["query"]
    assert "first: 100" in query
    assert "orderBy: {field: PUSHED_AT, direction: DESC}" in query


# ---- token_login


def test_token_login_asks_once_per_process(gw, mocked):
    mocked.get(f"{API}/user", json={"login": "example-dev"})
    assert gw.token_login() == "example-dev"
    assert gw.token_login() == "example-dev"
    assert len(mocked.calls) == 1
    assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_token_login_is_none_without_a_token_or_an_answer(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = ""
    assert LiveGateway().token_login() is None
    assert len(mocked.calls) == 0
    settings.GITHUB_TOKEN = TOKEN
    gateway = LiveGateway()
    mocked.get(f"{API}/user", status=401)
    assert gateway.token_login() is None
    mocked.replace(responses.GET, f"{API}/user", json={"login": "bad login!"})
    assert gateway.token_login() is None
    mocked.replace(responses.GET, f"{API}/user", json={"login": "example-dev"})
    assert gateway.token_login() == "example-dev"  # failures are not remembered


def rest_fallback(mocked):
    mocked.get(f"{API}/user", json={"login": "example-dev"})
    mocked.get(
        f"{API}/users/example-dev/repos",
        json=[
            {"full_name": "example-dev/Loop", "fork": True},
            {"full_name": "example-dev/notes", "fork": False},
            {"full_name": "example-dev/Gone", "fork": True},
        ],
    )
    mocked.get(
        f"{API}/repos/example-dev/Loop",
        json=repo_json("example-dev/Loop", fork=True, parent={"full_name": "LoopKit/Loop"}),
    )
    mocked.get(f"{API}/repos/example-dev/Gone", status=404)


@pytest.mark.parametrize(
    "graphql",
    [
        {"status": 502},
        {"status": 200, "json": {"errors": [{"message": "nope"}], "data": None}},
        {"status": 200, "json": {"data": {"viewer": {"repositories": {"nodes": []}}}}},
        {"status": 200, "json": {"unexpected": 1}},
        {"status": 403, "headers": {"X-RateLimit-Remaining": "0"}},
    ],
    ids=["502", "errors", "empty", "shape", "limited"],
)
def test_user_forks_falls_back_to_rest(gw, mocked, graphql):
    mocked.post(f"{API}/graphql", **graphql)
    rest_fallback(mocked)
    forks = gw.user_forks("whoever", None)
    assert [(f.full_name, f.parent, f.fork) for f in forks] == [
        ("example-dev/Loop", "LoopKit/Loop", True)
    ]
    listing = next(c for c in mocked.calls if "/users/example-dev/repos" in c.request.url)
    assert "type=owner" in listing.request.url
    assert "per_page=100" in listing.request.url


def test_the_rest_fallback_is_capped_at_100(gw, mocked):
    mocked.post(f"{API}/graphql", status=500)
    mocked.get(f"{API}/user", json={"login": "example-dev"})
    rows = [{"full_name": f"example-dev/r{i}", "fork": True} for i in range(100)] * 2
    mocked.get(f"{API}/users/example-dev/repos", json=rows)
    for i in range(100):
        mocked.get(
            f"{API}/repos/example-dev/r{i}",
            json=repo_json(f"example-dev/r{i}", fork=True, parent={"full_name": "a/b"}),
        )
    assert len(gw.user_forks("x", None)) == 100
    assert len(mocked.calls) == 1 + 1 + 1 + 100  # graphql, /user, listing, one per fork


def test_user_forks_with_no_token_at_all_is_empty(settings, mocked):
    settings.GITHUB_TOKEN = ""
    assert LiveGateway().user_forks("x", None) == []
    assert len(mocked.calls) == 0


def test_user_forks_when_github_is_down_even_for_the_fallback(gw, mocked):
    mocked.post(f"{API}/graphql", status=500)
    mocked.get(f"{API}/user", status=503)
    with pytest.raises(GitHubUnavailable):
        gw.user_forks("x", None)


# ---- team_membership, repo_permission


def test_team_membership(gw, mocked):
    url = f"{API}/orgs/nightscout/teams/trio-codeowners/memberships/example-dev"
    mocked.get(url, json={"state": "active", "role": "member"})
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is True
    mocked.replace(responses.GET, url, json={"state": "pending"})
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is False
    mocked.replace(responses.GET, url, status=404)
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is False
    mocked.replace(responses.GET, url, status=403)
    with pytest.raises(CannotCheck):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")
    mocked.replace(responses.GET, url, status=500)
    with pytest.raises(GitHubUnavailable):
        gw.team_membership("nightscout", "trio-codeowners", "example-dev")


def test_team_membership_without_a_token_cannot_be_checked(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = ""
    with pytest.raises(CannotCheck):
        LiveGateway().team_membership("nightscout", "x", "example-dev")
    assert len(mocked.calls) == 0


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"permission": "admin", "role_name": "admin"}, "admin"),
        ({"permission": "write", "role_name": "maintain"}, "maintain"),
        ({"permission": "write", "role_name": "write"}, "write"),
        ({"permission": "read", "role_name": "triage"}, "triage"),
        ({"permission": "read", "role_name": "read"}, "read"),
        ({"permission": "none", "role_name": "none"}, "none"),
        ({"permission": "push"}, "write"),  # GitHub's older word
        ({"permission": "pull"}, "read"),
        ({"permission": "write", "role_name": "release-manager"}, "write"),  # a custom role
        ({"permission": "banana", "role_name": "banana"}, "none"),
        ({}, "none"),
    ],
)
def test_repo_permission_mapping(gw, mocked, body, expected):
    mocked.get(f"{API}/repos/a/b/collaborators/example-dev/permission", json=body)
    assert gw.repo_permission("a/b", "example-dev", None) == expected


@pytest.mark.parametrize("status", [403, 404])
def test_repo_permission_falls_back_to_the_persons_own_view(gw, mocked, status):
    mocked.get(f"{API}/repos/a/b/collaborators/example-dev/permission", status=status)
    mocked.get(
        f"{API}/repos/a/b",
        json=repo_json(
            "a/b",
            permissions={
                "admin": False,
                "maintain": False,
                "push": True,
                "triage": True,
                "pull": True,
            },
        ),
    )
    assert gw.repo_permission("a/b", "example-dev", "ghu_theirs") == "write"
    assert mocked.calls[-1].request.headers["Authorization"] == "Bearer ghu_theirs"


@pytest.mark.parametrize(
    ("permissions", "expected"),
    [
        ({"admin": True, "push": True, "pull": True}, "admin"),
        ({"maintain": True, "push": True, "pull": True}, "maintain"),
        ({"triage": True, "pull": True}, "triage"),
        ({"pull": True}, "read"),
        ({}, "none"),
        (None, "none"),
    ],
)
def test_the_fallback_reads_permissions(gw, mocked, permissions, expected):
    mocked.get(f"{API}/repos/a/b/collaborators/example-dev/permission", status=403)
    body = repo_json("a/b")
    if permissions is not None:
        body["permissions"] = permissions
    mocked.get(f"{API}/repos/a/b", json=body)
    assert gw.repo_permission("a/b", "example-dev", "ghu_theirs") == expected


def test_repo_permission_without_a_way_to_ask_is_none(gw, mocked):
    mocked.get(f"{API}/repos/a/b/collaborators/example-dev/permission", status=403)
    assert gw.repo_permission("a/b", "example-dev", None) == "none"
    mocked.get(f"{API}/repos/a/b", status=404)
    assert gw.repo_permission("a/b", "example-dev", "ghu_theirs") == "none"


def test_repo_permission_when_github_is_down_is_unavailable(gw, mocked):
    mocked.get(f"{API}/repos/a/b/collaborators/example-dev/permission", status=500)
    with pytest.raises(GitHubUnavailable):
        gw.repo_permission("a/b", "example-dev", "ghu_theirs")


# ---- nothing a person types can change where a request goes


BAD_NAMES = ["../x", "a/b", "%2e%2e", "x?y", "x#y", "x y", "x\n", "..", ".", "", "a\\b", "é"]


@pytest.mark.parametrize("bad", BAD_NAMES)
def test_a_malicious_owner_or_repo_is_refused_without_a_request(gw, mocked, bad):
    calls = [
        lambda: gw.get_repo(f"{bad}/Trio"),
        lambda: gw.get_repo(f"nightscout/{bad}"),
        lambda: gw.read_file(f"{bad}/Trio", ".gitmodules", "main"),
        lambda: gw.read_file(f"nightscout/{bad}", ".gitmodules", "main"),
        lambda: gw.list_open_pulls(f"nightscout/{bad}", None),
        lambda: gw.get_pull(f"{bad}/Trio", 1),
        lambda: gw.team_membership(bad, "team", "example-dev"),
        lambda: gw.team_membership("nightscout", bad, "example-dev"),
        lambda: gw.repo_permission(f"nightscout/{bad}", "example-dev", None),
    ]
    for call in calls:
        with contextlib.suppress(NotFound):
            call()
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("bad", ["../../x", "a/../b", "/abs", "a//b", "..", "a b", "%2e%2e/x", ""])
def test_a_malicious_file_path_is_refused_without_a_request(gw, mocked, bad):
    with pytest.raises(NotFound):
        gw.read_file("nightscout/Trio", bad, "main")
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("name", ["nightscout", "a/b/c", ""])
def test_a_full_name_needs_exactly_one_slash(gw, mocked, name):
    with pytest.raises(NotFound):
        gw.get_repo(name)
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("bad", ["1", "1/../x", -1, 0, True, None, 1.5])
def test_a_pull_number_must_be_a_positive_integer(gw, mocked, bad):
    with pytest.raises(NotFound):
        gw.get_pull("nightscout/Trio", bad)
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("bad", ["../x", "a b", "x/y", "", "x\n", "a" * 40])
def test_a_malicious_login_is_not_asked_about(gw, mocked, bad):
    assert gw.team_membership("nightscout", "team", bad) is False
    assert gw.repo_permission("nightscout/Trio", bad, "ghu_theirs") == "none"
    assert len(mocked.calls) == 0


def test_ordinary_unusual_names_work(gw, mocked):
    mocked.get(f"{API}/repos/my-org/some.repo_name-2", json=repo_json("my-org/some.repo_name-2"))
    assert gw.get_repo("my-org/some.repo_name-2").owner == "my-org"


# ---- secrets stay out of logs and exceptions


def test_a_token_never_appears_in_logs_or_exceptions(gw, mocked, caplog):
    caplog.set_level(logging.DEBUG)
    mocked.get(f"{API}/repos/a/ok", json=repo_json("a/ok"))
    mocked.get(f"{API}/repos/a/gone", status=404, json={"message": "SECRET-BODY"})
    mocked.get(f"{API}/repos/a/down", status=500, body="SECRET-BODY")
    mocked.get(f"{API}/repos/a/limited", status=403, headers={"Retry-After": "5"})
    mocked.get(f"{API}/repos/a/refused", status=401, body="SECRET-BODY")
    mocked.get(f"{API}/repos/a/slow", body=requests.Timeout(f"slow {TOKEN}"))
    mocked.get(f"{API}/repos/a/q/pulls", status=200, json=[pull_json()], headers={"ETag": "x"})
    seen = []
    gw.get_repo("a/ok")
    gw.list_open_pulls("a/q", 'W/"e"')
    for name in ("gone", "down", "limited", "refused", "slow"):
        with pytest.raises((NotFound, GitHubUnavailable)) as raised:
            gw.get_repo(f"a/{name}")
        seen.append(str(raised.value))
        seen.append(repr(raised.value))
        assert raised.value.__cause__ is None
    log = caplog.text
    assert "github-request method=GET path=/repos/a/gone status=404" in log
    assert "github-request method=GET path=/repos/a/q/pulls status=200" in log
    for text in [log, *seen]:
        assert TOKEN not in text
        assert "SECRET-BODY" not in text
        assert "Bearer" not in text
        assert "state=open" not in text  # no query strings in logs
        assert 'W/"e"' not in text


# ---- threads


def test_each_thread_has_its_own_session(gw):
    sessions = {}

    def grab(name):
        sessions[name] = gw._session()

    threads = [threading.Thread(target=grab, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
        t.join()
    assert sessions["a"] is not sessions["b"]
    assert gw._session() is gw._session()


def test_calls_from_a_thread_pool_work(gw, mocked):
    from concurrent.futures import ThreadPoolExecutor

    for i in range(8):
        mocked.get(f"{API}/repos/a/r{i}/pulls", json=[pull_json(i + 1)])
    with ThreadPoolExecutor(4) as pool:
        pages = list(pool.map(lambda i: gw.list_open_pulls(f"a/r{i}", None), range(8)))
    assert [p.pulls[0].number for p in pages] == list(range(1, 9))


# ---- which gateway get_gateway() returns


def test_offline_is_the_fixtures_and_live_read_is_the_composite(settings):
    settings.LOCAL_MODE = "offline"
    assert isinstance(get_gateway(), FixtureGateway)
    settings.LOCAL_MODE = "live-read"
    gateway = get_gateway()
    assert type(gateway).__name__ == "CompositeGateway"
    assert isinstance(gateway._data, LiveGateway)
    assert isinstance(gateway._identity, FixtureGateway)


def test_the_composite_sends_data_to_github_and_identity_to_the_fixtures(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = TOKEN
    mocked.get(f"{API}/repos/nightscout/Trio", json=repo_json())
    mocked.get(f"{API}/repos/nightscout/Trio/pulls", json=[pull_json()])
    gateway = get_gateway()
    assert gateway.get_repo("nightscout/Trio").full_name == "nightscout/Trio"
    assert gateway.list_open_pulls("nightscout/Trio", None).pulls[0].number == 7
    n = len(mocked.calls)
    fixtures = gateway._identity
    fixtures.identities["example-dev"].teams.add("nightscout/trio-codeowners")
    try:
        assert gateway.team_membership("nightscout", "trio-codeowners", "example-dev") is True
        assert gateway.repo_permission("nightscout/Trio", "example-dev", None) == "none"
    finally:
        fixtures.identities["example-dev"].teams.discard("nightscout/trio-codeowners")
    assert len(mocked.calls) == n  # identity made no request


def test_outside_local_mode_the_gateway_is_the_live_one_reading_through_apps(settings):
    settings.LOCAL_MODE = None
    assert isinstance(get_gateway(), LiveGateway)
    settings.LOCAL_MODE = "real-sign-in"
    assert isinstance(get_gateway(), LiveGateway)


# ---- the code at a commit (autofill)


def test_a_tarball_is_read_through_the_redirect_without_the_token(gw, mocked):
    sha = "b" * 40
    blob = "https://codeload.github.com/jwoglom/TandemKit/legacy.tar.gz/" + sha
    mocked.get(
        f"{API}/repos/jwoglom/TandemKit/tarball/{sha}", status=302, headers={"Location": blob}
    )
    mocked.get(blob, body=b"\x1f\x8bdata")
    out = io.BytesIO()
    assert gw.download_tarball("jwoglom/TandemKit", sha, 1000, out) is None
    assert out.getvalue() == b"\x1f\x8bdata"
    assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert "Authorization" not in mocked.calls[1].request.headers


def test_a_tarball_past_the_cap_or_not_there_or_not_a_commit_is_refused(gw, mocked):
    from github.client import DownloadTooLarge

    sha = "c" * 40
    blob = "https://codeload.github.com/nightscout/Trio/legacy.tar.gz/" + sha
    mocked.get(f"{API}/repos/nightscout/Trio/tarball/{sha}", status=302, headers={"Location": blob})
    mocked.get(blob, body=b"x" * 11)
    out = io.BytesIO()
    with pytest.raises(DownloadTooLarge):
        gw.download_tarball("nightscout/Trio", sha, 10, out)
    mocked.get(f"{API}/repos/nightscout/Trio/tarball/{'d' * 40}", status=404)
    with pytest.raises(NotFound):
        gw.download_tarball("nightscout/Trio", "d" * 40, 10, out)
    with pytest.raises(NotFound):
        gw.download_tarball("nightscout/Trio", "main", 10, out)
    assert len(out.getvalue()) <= 10  # never more than the cap
    assert len(mocked.calls) == 3  # a ref that is not a commit asks nothing


# ---- an owner's repositories (discover = "org")


def test_an_organisations_repositories_follow_next_links_and_say_archived(gw, mocked):
    path = "/orgs/example-org/repos"
    mocked.get(
        f"{API}{path}",
        match=[responses.matchers.query_param_matcher({"type": "all", "per_page": "100"})],
        json=[repo_json("example-org/app"), repo_json("example-org/old", archived=True)],
        headers={"Link": f'<{API}{path}?type=all&per_page=100&page=2>; rel="next"'},
    )
    mocked.get(
        f"{API}{path}",
        match=[
            responses.matchers.query_param_matcher({"type": "all", "per_page": "100", "page": "2"})
        ],
        json=[repo_json("example-org/old", archived=True), repo_json("example-org/lib")],
    )
    found = gw.list_owner_repos("example-org")
    assert [(r.full_name, r.archived) for r in found] == [
        ("example-org/app", False),
        ("example-org/old", True),  # repeated on the next page: once
        ("example-org/lib", False),
    ]
    assert mocked.calls[1].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_an_owner_that_is_no_organisation_is_read_as_a_user(gw, mocked):
    mocked.get(f"{API}/orgs/someone/repos", status=404, json={"message": "Not Found"})
    mocked.get(f"{API}/users/someone/repos", json=[repo_json("someone/tool")])
    assert [r.full_name for r in gw.list_owner_repos("someone")] == ["someone/tool"]
    mocked.get(f"{API}/orgs/nobody/repos", status=404, json={"message": "Not Found"})
    mocked.get(f"{API}/users/nobody/repos", status=404, json={"message": "Not Found"})
    with pytest.raises(NotFound):
        gw.list_owner_repos("nobody")


def test_an_owner_name_that_is_not_one_asks_nothing(gw, mocked):
    for bad in ("", "a/b", "../x", "-x", "x" * 40):
        with pytest.raises(NotFound):
            gw.list_owner_repos(bad)
    assert len(mocked.calls) == 0


def test_an_owners_repositories_github_fails_to_give_is_unavailable(gw, mocked):
    mocked.get(f"{API}/orgs/example-org/repos", status=502, json={})
    with pytest.raises(GitHubUnavailable):
        gw.list_owner_repos("example-org")
