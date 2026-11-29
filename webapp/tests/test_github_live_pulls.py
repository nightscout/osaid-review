"""The live reads behind the pull request page, against canned HTTP (`responses`): no network."""

import itertools
import json
from datetime import UTC, datetime
from unittest import mock

import pytest
import requests
import responses

from github import GitHubUnavailable, NotFound
from github import live_pulls as pulls_module
from github.gateway import Participant
from github.live import LiveGateway
from pulls import joblog

API = "https://api.github.com"
GRAPHQL = f"{API}/graphql"
TOKEN = "ghp_SECRETSECRETSECRET1234567890"
REPO = "nightscout/Trio"
BASE = f"{API}/repos/{REPO}"
SHA = "a" * 40
SHA2 = "b" * 40
SHA3 = "c" * 40
BLOB = "https://blob.example.net/logs/9?sig=SIGNED-SECRET"


@pytest.fixture
def gw(settings) -> LiveGateway:
    """The gateway as live-read local mode uses it: one personal token for everything."""
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = TOKEN
    return LiveGateway()


@pytest.fixture(autouse=True)
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock_:
        yield mock_


def when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def next_link(path: str, page: int) -> dict[str, str]:
    return {"Link": f'<{API}{path}?per_page=100&page={page}>; rel="next"'}


def serve_pages(mocked, path: str, pages: list, key: str | None = None) -> None:
    """Register `pages` for one URL, each linking to the next, served in order."""
    for number, page in enumerate(pages, start=1):
        body = page if key is None else {key: page}
        last = number == len(pages)
        mocked.get(
            f"{API}{path}",
            json=body,
            headers={} if last else next_link(path, number + 1),
        )


# ---------------------------------------------------------------- shapes GitHub sends


def pull_json(number=7, **extra):
    row = {
        "number": number,
        "title": "Add a thing",
        "body": "Adds a thing.",
        "body_html": '<p>Adds a thing.</p><img src="https://private-user-images.githubusercontent.com/1/a.png?jwt=x">',
        "user": {"login": "example-dev"},
        "author_association": "FIRST_TIME_CONTRIBUTOR",
        "draft": False,
        "head": {"ref": "thing", "sha": SHA, "repo": {"full_name": "example-dev/Trio"}},
        "base": {"ref": "dev", "repo": {"full_name": REPO}},
        "labels": [{"name": "bug"}],
        "updated_at": "2026-11-20T10:30:00Z",
        "created_at": "2026-11-18T09:00:00Z",
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "state": "open",
        "merged_at": None,
        "closed_at": None,
        "additions": 12,
        "deletions": 3,
        "changed_files": 2,
        "commits": 4,
        "comments": 5,
        "review_comments": 2,
    }
    row.update(extra)
    return row


def commit_json(sha=SHA, **extra):
    row = {
        "sha": sha,
        "commit": {
            "message": "Fix the thing\n\nLonger explanation.",
            "author": {"name": "Example Dev", "date": "2026-11-19T08:00:00Z"},
            "committer": {"name": "Example Dev", "date": "2026-11-19T08:05:00Z"},
        },
        "author": {"login": "example-dev"},
        "parents": [{"sha": SHA2}],
    }
    row.update(extra)
    return row


def file_json(name="app/a.swift", **extra):
    row = {
        "filename": name,
        "status": "modified",
        "additions": 3,
        "deletions": 1,
        "patch": "@@ -1,2 +1,4 @@\n a\n+b",
    }
    row.update(extra)
    return row


def timeline_nodes():
    return [
        {
            "__typename": "IssueComment",
            "author": {"__typename": "User", "login": "example-dev"},
            "bodyHTML": "<p>hello</p>",
            "createdAt": "2026-11-20T10:00:00Z",
            "url": f"https://github.com/{REPO}/pull/7#issuecomment-1",
        },
        {
            "__typename": "PullRequestReview",
            "author": {"__typename": "Bot", "login": "example-checker"},
            "bodyHTML": "<p>no</p>",
            "createdAt": "2026-11-20T11:00:00Z",
            "submittedAt": "2026-11-20T11:01:00Z",
            "url": f"https://github.com/{REPO}/pull/7#pullrequestreview-2",
            "state": "CHANGES_REQUESTED",
            "comments": {"totalCount": 3},
        },
        {  # a review nobody but its author can see yet
            "__typename": "PullRequestReview",
            "author": {"__typename": "User", "login": "another-example"},
            "bodyHTML": "",
            "createdAt": "2026-11-20T11:30:00Z",
            "submittedAt": None,
            "url": "https://github.com/x/y",
            "state": "PENDING",
            "comments": {"totalCount": 0},
        },
        {
            "__typename": "PullRequestCommit",
            "commit": {
                "oid": SHA,
                "message": "Fix the thing",
                "committedDate": "2026-11-20T12:00:00Z",
                "authoredDate": "2026-11-20T11:59:00Z",
                "author": {"name": "Example Dev", "user": {"login": "example-dev"}},
                "statusCheckRollup": {"state": "EXPECTED"},
            },
        },
        {
            "__typename": "PullRequestCommit",
            "commit": {
                "oid": SHA2,
                "message": "Second",
                "committedDate": "2026-11-20T12:30:00Z",
                "authoredDate": "2026-11-20T12:29:00Z",
                "author": {"name": "Someone Unmatched", "user": None},
                "statusCheckRollup": None,
            },
        },
        {
            "__typename": "HeadRefForcePushedEvent",
            "actor": {"__typename": "User", "login": "example-dev"},
            "createdAt": "2026-11-20T13:00:00Z",
            "beforeCommit": {"oid": SHA},
            "afterCommit": {"oid": SHA3},
        },
        {
            "__typename": "ReadyForReviewEvent",
            "actor": {"__typename": "User", "login": "example-dev"},
            "createdAt": "2026-11-20T13:10:00Z",
        },
        {"__typename": "ClosedEvent", "actor": None, "createdAt": "2026-11-20T14:00:00Z"},
        {
            "__typename": "MergedEvent",
            "actor": {"__typename": "User", "login": "sample-contributor"},
            "createdAt": "2026-11-20T15:00:00Z",
        },
        {"__typename": "SomethingNew", "createdAt": "2026-11-20T16:00:00Z"},
        None,
    ]


def graphql_pull(field: str, nodes, has_next=False, cursor="c1"):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    field: {
                        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                        "nodes": nodes,
                    }
                }
            }
        }
    }


def timeline_page(nodes, has_previous=False, cursor="c1"):
    """A page of the conversation, which is read from its end backwards."""
    page = graphql_pull("timelineItems", nodes)
    connection = page["data"]["repository"]["pullRequest"]["timelineItems"]
    connection["pageInfo"] = {"hasPreviousPage": has_previous, "startCursor": cursor}
    return page


def sent_graphql(call) -> dict:
    return json.loads(call.request.body)


# ---------------------------------------------------------------- get_pull_detail


def test_pull_detail_maps_fields_and_asks_for_the_html_body(gw, mocked):
    mocked.get(f"{BASE}/pulls/7", json=pull_json(merged_at="2026-11-21T08:00:00Z"))
    detail = gw.get_pull_detail(REPO, 7)
    assert detail.info.number == 7
    assert detail.info.head_sha == SHA
    assert detail.body_html.startswith("<p>Adds a thing.</p>")
    assert detail.created_at == when("2026-11-18T09:00:00+00:00")
    assert detail.merged_at == datetime(2026, 11, 21, 8, tzinfo=UTC)
    assert detail.closed_at is None
    assert (detail.additions, detail.deletions, detail.changed_files, detail.commits) == (
        12,
        3,
        2,
        4,
    )
    assert detail.comments == 7  # conversation comments plus comments on the code
    assert mocked.calls[0].request.headers["Accept"] == "application/vnd.github.full+json"


def test_pull_detail_without_a_body_has_an_empty_html(gw, mocked):
    mocked.get(f"{BASE}/pulls/7", json=pull_json(body=None, body_html=None))
    assert gw.get_pull_detail(REPO, 7).body_html == ""


def test_pull_detail_is_kept_for_four_minutes_only(gw, mocked):
    mocked.get(f"{BASE}/pulls/7", json=pull_json(), headers={"ETag": 'W/"p"'})
    with mock.patch.object(pulls_module.caching, "set", wraps=pulls_module.caching.set) as stored:
        gw.get_pull_detail(REPO, 7)
    assert stored.call_args.args[2] == 240


# ---------------------------------------------------------------- the ETag cache


def test_a_second_read_sends_the_etag_and_a_304_returns_what_was_kept(gw, mocked):
    mocked.get(f"{BASE}/pulls/7/commits", json=[commit_json()], headers={"ETag": 'W/"c1"'})
    mocked.get(f"{BASE}/pulls/7/commits", status=304)
    first = gw.pull_commits(REPO, 7)
    second = gw.pull_commits(REPO, 7)
    assert first == second
    assert "If-None-Match" not in mocked.calls[0].request.headers
    assert mocked.calls[1].request.headers["If-None-Match"] == 'W/"c1"'


def test_the_cache_key_leaves_the_token_out_but_the_request_still_carries_it(gw, settings, mocked):
    mocked.get(f"{BASE}/pulls/7/commits", json=[commit_json()], headers={"ETag": 'W/"c1"'})
    mocked.get(f"{BASE}/pulls/7/commits", status=304)
    gw.pull_commits(REPO, 7)
    settings.GITHUB_TOKEN = "ghp_ANOTHERTOKEN0987654321"
    gw.pull_commits(REPO, 7)
    assert mocked.calls[1].request.headers["Authorization"] == "Bearer ghp_ANOTHERTOKEN0987654321"
    assert "If-None-Match" in mocked.calls[1].request.headers


def test_a_token_that_cannot_read_gets_its_404_not_the_kept_copy(gw, mocked):
    mocked.get(f"{BASE}/pulls/7/commits", json=[commit_json()], headers={"ETag": 'W/"c1"'})
    mocked.get(f"{BASE}/pulls/7/commits", status=404)
    gw.pull_commits(REPO, 7)
    with pytest.raises(NotFound):
        gw.pull_commits(REPO, 7)


def test_different_accept_headers_and_queries_are_kept_apart(gw, mocked):
    mocked.get(f"{BASE}/pulls/7", json=pull_json(), headers={"ETag": 'W/"p"'})
    mocked.get(f"{BASE}/pulls/8", json=pull_json(8), headers={"ETag": 'W/"q"'})
    gw.get_pull_detail(REPO, 7)
    gw.get_pull_detail(REPO, 8)
    assert "If-None-Match" not in mocked.calls[1].request.headers


def test_a_huge_reply_is_not_kept(gw, mocked):
    mocked.get(f"{BASE}/pulls/7/commits", json=[commit_json()], headers={"ETag": 'W/"c1"'})
    with mock.patch.object(pulls_module, "MAX_CACHED_BYTES", 10):
        gw.pull_commits(REPO, 7)
    gw.pull_commits(REPO, 7)
    assert "If-None-Match" not in mocked.calls[1].request.headers


def test_graphql_is_never_cached(gw, mocked):
    mocked.post(GRAPHQL, json=graphql_pull("timelineItems", []), headers={"ETag": 'W/"g"'})
    gw.pull_timeline(REPO, 7)
    gw.pull_timeline(REPO, 7)
    assert "If-None-Match" not in mocked.calls[1].request.headers
    assert len(mocked.calls) == 2


# ---------------------------------------------------------------- pull_timeline


def test_timeline_maps_every_kind(gw, mocked):
    mocked.post(GRAPHQL, json=graphql_pull("timelineItems", timeline_nodes()))
    timeline = gw.pull_timeline(REPO, 7)
    assert timeline.complete is True
    kinds = [e.kind for e in timeline.events]
    assert kinds == [
        "comment",
        "review",
        "commit",
        "commit",
        "force_push",
        "ready_for_review",
        "closed",
        "merged",
    ]
    comment, review, commit, unmatched, push, ready, closed, merged = timeline.events
    assert (comment.actor, comment.actor_is_bot, comment.body_html) == (
        "example-dev",
        False,
        "<p>hello</p>",
    )
    assert comment.html_url == f"https://github.com/{REPO}/pull/7#issuecomment-1"
    assert (review.actor, review.actor_is_bot) == ("example-checker", True)
    assert (review.review_state, review.review_comments) == ("changes_requested", 3)
    assert review.at == when("2026-11-20T11:01:00+00:00")
    assert (commit.sha, commit.actor, commit.author_name, commit.checks) == (
        SHA,
        "example-dev",
        "Example Dev",
        "pending",
    )
    assert commit.message == "Fix the thing"
    assert (unmatched.actor, unmatched.author_name, unmatched.checks) == (
        "",
        "Someone Unmatched",
        "",
    )
    assert (push.sha, push.before_sha, push.actor) == (SHA3, SHA, "example-dev")
    assert ready.actor == "example-dev"
    assert closed.actor == "ghost"
    assert merged.actor == "sample-contributor"
    assert all(e.at.tzinfo is not None for e in timeline.events)


def test_a_bot_is_known_by_its_login_too(gw, mocked):
    node = timeline_nodes()[0]
    node["author"] = {"__typename": "User", "login": "example-app[bot]"}
    mocked.post(GRAPHQL, json=graphql_pull("timelineItems", [node]))
    assert gw.pull_timeline(REPO, 7).events[0].actor_is_bot is True


def test_a_link_to_another_host_is_not_kept(gw, mocked):
    node = timeline_nodes()[0]
    node["url"] = "https://evil.example/phish"
    mocked.post(GRAPHQL, json=graphql_pull("timelineItems", [node]))
    assert gw.pull_timeline(REPO, 7).events[0].html_url == ""


def test_the_query_takes_its_names_as_variables(gw, mocked):
    mocked.post(GRAPHQL, json=timeline_page([]))
    gw.pull_timeline(REPO, 7)
    body = sent_graphql(mocked.calls[0])
    assert body["variables"] == {"owner": "nightscout", "name": "Trio", "number": 7, "before": None}
    assert "nightscout" not in body["query"]
    assert "Trio" not in body["query"]
    assert "HEAD_REF_FORCE_PUSHED_EVENT" in body["query"]
    assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_timeline_reads_backwards_from_the_newest_and_keeps_the_order(gw, mocked):
    newest, oldest = timeline_nodes()[-3:-2], timeline_nodes()[:1]  # merged, then a comment
    mocked.post(GRAPHQL, json=timeline_page(newest, True, "cur-1"))
    mocked.post(GRAPHQL, json=timeline_page(oldest))
    timeline = gw.pull_timeline(REPO, 7)
    assert [e.kind for e in timeline.events] == ["comment", "merged"]
    assert timeline.complete is True
    assert sent_graphql(mocked.calls[1])["variables"]["before"] == "cur-1"
    assert "last: 100" in sent_graphql(mocked.calls[0])["query"]


def test_timeline_stops_at_five_pages_dropping_the_oldest(gw, mocked):
    """A conversation longer than the cap loses its start, never its latest entries."""
    for n in range(6):  # each page reaches further back: the 25th, then the 24th, ...
        node = {**timeline_nodes()[0], "createdAt": f"2026-11-{25 - n}T10:00:00Z"}
        mocked.post(GRAPHQL, json=timeline_page([node], True, f"cur-{n}"))
    timeline = gw.pull_timeline(REPO, 7)
    assert len(mocked.calls) == 5
    assert timeline.complete is False
    assert [e.at.day for e in timeline.events] == [21, 22, 23, 24, 25]


def test_graphql_not_found_is_not_found(gw, mocked):
    mocked.post(
        GRAPHQL,
        json={
            "data": {"repository": {"pullRequest": None}},
            "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}],
        },
    )
    with pytest.raises(NotFound):
        gw.pull_timeline(REPO, 7)


@pytest.mark.parametrize(
    "body",
    [
        {"data": {"repository": None}},
        {"data": {"repository": {"pullRequest": None}}},
        {"data": {"repository": {"pullRequest": {"timelineItems": None}}}},
    ],
)
def test_a_null_repository_or_pull_request_is_not_found(gw, mocked, body):
    mocked.post(GRAPHQL, json=body)
    with pytest.raises(NotFound):
        gw.pull_timeline(REPO, 7)


@pytest.mark.parametrize(
    "body",
    [
        {"errors": [{"type": "RATE_LIMITED", "message": "SECRET-BODY"}]},
        {"errors": "boom"},
        {"data": None},
        {"data": []},
        [],
        {"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": "x"}}}}},
        {"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": []}}}}},
    ],
)
def test_other_graphql_trouble_is_unavailable(gw, mocked, body):
    mocked.post(GRAPHQL, json=body)
    with pytest.raises(GitHubUnavailable) as raised:
        gw.pull_timeline(REPO, 7)
    assert "SECRET-BODY" not in str(raised.value)


def test_a_timeline_node_in_the_wrong_shape_is_unavailable(gw, mocked):
    node = {"__typename": "IssueComment", "author": None, "createdAt": "yesterday"}
    mocked.post(GRAPHQL, json=graphql_pull("timelineItems", [node]))
    with pytest.raises(GitHubUnavailable):
        gw.pull_timeline(REPO, 7)


# ---------------------------------------------------------------- review_threads


def thread_node(**extra):
    node = {
        "isResolved": False,
        "isOutdated": True,
        "path": "app/a.swift",
        "line": None,
        "originalLine": 12,
        "diffSide": "RIGHT",
        "comments": {
            "nodes": [
                {
                    "author": {"login": "another-example"},
                    "bodyHTML": "<p>why?</p>",
                    "createdAt": "2026-11-20T10:00:00Z",
                    "url": f"https://github.com/{REPO}/pull/7#discussion_r1",
                    "pullRequestReview": {"databaseId": 99},
                    "originalCommit": {"oid": SHA},
                },
                {
                    "author": None,
                    "bodyHTML": "<p>because</p>",
                    "createdAt": "2026-11-20T10:05:00Z",
                    "url": f"https://github.com/{REPO}/pull/7#discussion_r2",
                    "pullRequestReview": None,
                    "originalCommit": {"oid": SHA2},
                },
            ]
        },
    }
    node.update(extra)
    return node


def test_review_threads_map_each_field(gw, mocked):
    empty = thread_node(comments={"nodes": []})
    mocked.post(GRAPHQL, json=graphql_pull("reviewThreads", [thread_node(), empty]))
    threads = gw.review_threads(REPO, 7)
    assert len(threads) == 1  # a thread with no comments shows nothing
    thread = threads[0]
    assert (thread.path, thread.line, thread.original_line) == ("app/a.swift", None, 12)
    assert (thread.side, thread.resolved, thread.outdated) == ("RIGHT", False, True)
    assert thread.commit_sha == SHA  # the first comment's
    assert [c.author for c in thread.comments] == ["another-example", "ghost"]
    assert thread.comments[0].review_id == 99
    assert thread.comments[1].review_id is None
    assert thread.html_url == f"https://github.com/{REPO}/pull/7#discussion_r1"
    assert thread.comments[0].created_at == when("2026-11-20T10:00:00+00:00")


def test_review_threads_left_side_and_pages(gw, mocked):
    mocked.post(GRAPHQL, json=graphql_pull("reviewThreads", [thread_node(diffSide="LEFT")], True))
    mocked.post(GRAPHQL, json=graphql_pull("reviewThreads", [thread_node(isResolved=True)]))
    threads = gw.review_threads(REPO, 7)
    assert [(t.side, t.resolved) for t in threads] == [("LEFT", False), ("RIGHT", True)]


def test_review_threads_not_found(gw, mocked):
    mocked.post(GRAPHQL, json={"data": {"repository": None}})
    with pytest.raises(NotFound):
        gw.review_threads(REPO, 7)


# ---------------------------------------------------------------- row_facts


def row_node(number, *, oid=SHA, rollup="FAILURE", checks=None, statuses=None, **extra):
    node = {
        "number": number,
        "additions": 10,
        "deletions": 2,
        "reviewDecision": "CHANGES_REQUESTED",
        "totalCommentsCount": 4,
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": oid,
                        "statusCheckRollup": {
                            "state": rollup,
                            "contexts": {
                                "checkRunCountsByState": checks
                                if checks is not None
                                else [
                                    {"state": "FAILURE", "count": 2},
                                    {"state": "TIMED_OUT", "count": 1},
                                    {"state": "IN_PROGRESS", "count": 1},
                                    {"state": "QUEUED", "count": 2},
                                    {"state": "SUCCESS", "count": 5},
                                    {"state": "SKIPPED", "count": 1},
                                    {"state": "STALE", "count": 7},
                                ],
                                "statusContextCountsByState": statuses
                                if statuses is not None
                                else [
                                    {"state": "ERROR", "count": 1},
                                    {"state": "PENDING", "count": 1},
                                    {"state": "SUCCESS", "count": 1},
                                ],
                            },
                        },
                    }
                }
            ]
        },
    }
    node.update(extra)
    return node


def rows_reply(nodes, has_next=False):
    return {
        "data": {
            "repository": {
                "pullRequests": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": "x"},
                    "nodes": nodes,
                }
            }
        }
    }


def test_row_facts_say_the_repositorys_name_and_id_at_no_extra_cost(gw, mocked):
    reply = rows_reply([row_node(7)])
    reply["data"]["repository"].update(nameWithOwner="nightscout/Trio", databaseId=1234567)
    mocked.post(GRAPHQL, json=reply)
    page = gw.row_facts(REPO, 1)
    assert (page.full_name, page.repo_id) == ("nightscout/Trio", 1234567)
    assert list(page.facts) == [7]
    assert len(mocked.calls) == 1
    query = json.loads(mocked.calls[0].request.body)["query"]
    assert "nameWithOwner databaseId" in query
    # an answer without them names nothing
    mocked.replace(responses.POST, GRAPHQL, json=rows_reply([row_node(7)]))
    page = gw.row_facts(REPO, 1)
    assert (page.full_name, page.repo_id) == ("", None)


def test_row_facts_count_checks_the_way_the_rows_show_them(gw, mocked):
    bare = row_node(
        8,
        oid=SHA2,
        reviewDecision=None,
        commits={"nodes": [{"commit": {"oid": SHA2, "statusCheckRollup": None}}]},
    )
    approved = row_node(9, rollup="SUCCESS", checks=[], statuses=[], reviewDecision="APPROVED")
    mocked.post(GRAPHQL, json=rows_reply([row_node(7), bare, approved]))
    page = gw.row_facts(REPO)
    assert page.complete is True
    seven = page.facts[7]
    assert (seven.head_sha, seven.checks, seven.review) == (SHA, "failure", "changes_requested")
    assert (seven.failed, seven.running, seven.passed) == (4, 4, 7)  # stale counts for nothing
    assert (seven.comments, seven.additions, seven.deletions) == (4, 10, 2)
    eight = page.facts[8]
    assert (eight.checks, eight.review, eight.failed, eight.running, eight.passed) == (
        "",
        "",
        0,
        0,
        0,
    )
    nine = page.facts[9]
    assert (nine.checks, nine.review) == ("success", "approved")
    variables = sent_graphql(mocked.calls[0])["variables"]
    assert variables == {"owner": "nightscout", "name": "Trio", "first": 100, "after": None}
    assert "first: $first" in sent_graphql(mocked.calls[0])["query"]


@pytest.mark.parametrize(
    ("latest", "review"),
    [
        (["APPROVED"], "approved"),
        (["APPROVED", "CHANGES_REQUESTED"], "changes_requested"),
        (["COMMENTED"], ""),
        ([], ""),
    ],
)
def test_with_no_review_rule_the_decision_comes_from_the_latest_reviews(gw, mocked, latest, review):
    """GitHub leaves reviewDecision null where the base branch requires no review."""
    node = row_node(
        7,
        reviewDecision=None,
        latestOpinionatedReviews={"nodes": [{"state": state} for state in latest]},
    )
    mocked.post(GRAPHQL, json=rows_reply([node]))
    assert gw.row_facts(REPO).facts[7].review == review


def person(login, kind="User"):
    return {"__typename": kind, "login": login}


def test_row_facts_name_the_people_who_reviewed_or_commented(gw, mocked):
    node = row_node(
        7,
        author={"login": "example-dev"},
        latestOpinionatedReviews={
            "nodes": [
                {"state": "APPROVED", "author": person("another-example")},
                {"state": "CHANGES_REQUESTED", "author": person("sample-contributor")},
            ]
        },
        reviews={
            "nodes": [
                {"state": "COMMENTED", "createdAt": "2026-11-02T10:00:00Z",
                 "author": person("sample-contributor")},
                {"state": "APPROVED", "createdAt": "2026-11-03T10:00:00Z",
                 "author": person("another-example")},
                {"state": "PENDING", "createdAt": "2026-11-01T09:00:00Z",
                 "author": person("still-writing")},
            ]
        },
        comments={
            "nodes": [
                {"createdAt": "2026-11-01T10:00:00Z", "author": person("third-example")},
                {"createdAt": "2026-11-01T11:00:00Z", "author": person("Example-Dev")},
                {"createdAt": "2026-11-01T12:00:00Z", "author": person("a-bot", "Bot")},
                {"createdAt": "2026-11-01T13:00:00Z", "author": None},  # a deleted account
                {"createdAt": "2026-11-04T10:00:00Z", "author": person("fourth-example")},
                {"createdAt": "2026-11-05T10:00:00Z", "author": person("third-example")},
            ]
        },
    )  # fmt: skip
    mocked.post(GRAPHQL, json=rows_reply([node]))
    assert gw.row_facts(REPO).facts[7].people == (
        # a say first, then comments; each in the order they first took part; not the author
        Participant("sample-contributor", "changes_requested"),
        Participant("another-example", "approved"),
        Participant("third-example", "commented"),
        Participant("fourth-example", "commented"),
    )
    query = sent_graphql(mocked.calls[0])["query"]
    assert "reviews(last: 50)" in query and "comments(last: 50)" in query


def test_a_row_with_no_reviews_or_comments_names_no_one(gw, mocked):
    mocked.post(GRAPHQL, json=rows_reply([row_node(7)]))
    assert gw.row_facts(REPO).facts[7].people == ()


def test_a_review_rule_decision_wins_over_the_latest_reviews(gw, mocked):
    node = row_node(
        7,
        reviewDecision="REVIEW_REQUIRED",
        latestOpinionatedReviews={"nodes": [{"state": "APPROVED"}]},
    )
    mocked.post(GRAPHQL, json=rows_reply([node]))
    assert gw.row_facts(REPO).facts[7].review == "review_required"


def test_row_facts_stop_at_the_page_cap(gw, mocked):
    mocked.post(GRAPHQL, json=rows_reply([row_node(1)], True))
    page = gw.row_facts(REPO)
    assert len(mocked.calls) == 5
    assert page.complete is False
    assert list(page.facts) == [1]


def test_the_facts_query_asks_for_as_many_pull_requests_as_are_open(gw, mocked):
    """GitHub charges a query by the most nodes it could return: three open pull requests are
    asked for as three, which costs 1 point where a page of 100 costs 5."""
    mocked.post(GRAPHQL, json=rows_reply([row_node(1), row_node(2), row_node(3)], True))
    page = gw.row_facts(REPO, 3)
    assert len(mocked.calls) == 1  # one page holds them all; one opened since waits
    assert sent_graphql(mocked.calls[0])["variables"]["first"] == 3
    assert sorted(page.facts) == [1, 2, 3] and page.complete is False


def test_a_facts_query_for_many_pull_requests_takes_pages_of_100_up_to_what_they_need(gw, mocked):
    mocked.post(GRAPHQL, json=rows_reply([row_node(1)], True))
    gw.row_facts(REPO, 250)
    assert len(mocked.calls) == 3
    assert {sent_graphql(c)["variables"]["first"] for c in mocked.calls} == {100}


def test_no_facts_query_for_a_repository_with_nothing_open(gw, mocked):
    assert gw.row_facts(REPO, 0).facts == {}
    assert len(mocked.calls) == 0


def test_row_facts_of_an_unreadable_repository(gw, mocked):
    mocked.post(GRAPHQL, json={"data": {"repository": None}})
    with pytest.raises(NotFound):
        gw.row_facts(REPO)


# ---------------------------------------------------------------- commits and files


def test_pull_commits_map_and_follow_pages(gw, mocked):
    path = "/repos/nightscout/Trio/pulls/7/commits"
    no_account = commit_json(SHA2, author=None)
    serve_pages(mocked, path, [[commit_json()], [no_account]])
    commits = gw.pull_commits(REPO, 7)
    assert [c.sha for c in commits] == [SHA, SHA2]
    first = commits[0]
    assert (first.author_login, first.author_name) == ("example-dev", "Example Dev")
    assert first.message.startswith("Fix the thing\n\n")
    assert first.parents == (SHA2,)
    assert first.authored_at == when("2026-11-19T08:00:00+00:00")
    assert first.committed_at == when("2026-11-19T08:05:00+00:00")
    assert commits[1].author_login == ""
    assert mocked.calls[0].request.params["per_page"] == "100"


def test_pull_commits_stop_at_three_pages(gw, mocked):
    path = "/repos/nightscout/Trio/pulls/7/commits"
    serve_pages(mocked, path, [[commit_json()]] * 6)
    assert len(gw.pull_commits(REPO, 7)) == 3
    assert len(mocked.calls) == 3


def test_pull_files_map_and_a_missing_patch_is_none(gw, mocked):
    path = "/repos/nightscout/Trio/pulls/7/files"
    binary = file_json("img.png", status="added", additions=0, deletions=0)
    del binary["patch"]
    renamed = file_json("new.swift", status="renamed", previous_filename="old.swift")
    serve_pages(mocked, path, [[file_json()], [binary, renamed]])
    files = gw.pull_files(REPO, 7)
    assert files.complete is True
    a, img, new = files.files
    assert (a.path, a.status, a.additions, a.deletions) == ("app/a.swift", "modified", 3, 1)
    assert a.patch.startswith("@@")
    assert img.patch is None
    assert (new.previous_path, new.status) == ("old.swift", "renamed")


def test_an_unknown_file_status_is_changed(gw, mocked):
    mocked.get(f"{BASE}/pulls/7/files", json=[file_json(status="mystery")])
    assert gw.pull_files(REPO, 7).files[0].status == "changed"


def test_pull_files_stop_at_thirty_pages(gw, mocked):
    path = "/repos/nightscout/Trio/pulls/7/files"
    serve_pages(mocked, path, [[file_json()]] * 40)
    files = gw.pull_files(REPO, 7)
    assert len(mocked.calls) == 30
    assert len(files.files) == 30
    assert files.complete is False


def test_a_later_page_that_will_not_load_makes_files_incomplete(gw, mocked):
    path = "/repos/nightscout/Trio/pulls/7/files"
    mocked.get(f"{API}{path}", json=[file_json()], headers=next_link(path, 2))
    mocked.get(f"{API}{path}?per_page=100&page=2", status=404)
    files = gw.pull_files(REPO, 7)
    assert (len(files.files), files.complete) == (1, False)


def test_commit_diff_collects_the_files_of_every_page(gw, mocked):
    path = f"/repos/nightscout/Trio/commits/{SHA}"
    serve_pages(
        mocked,
        path,
        [
            {**commit_json(), "files": [file_json("a")]},
            {**commit_json(), "files": [file_json("b")]},
        ],
    )
    diff = gw.commit_diff(REPO, SHA)
    assert diff.commit.sha == SHA
    assert [f.path for f in diff.files.files] == ["a", "b"]
    assert diff.files.complete is True


def test_commit_diff_with_no_files_key(gw, mocked):
    mocked.get(f"{BASE}/commits/{SHA}", json=commit_json())
    assert gw.commit_diff(REPO, SHA).files.files == ()


def test_commit_diff_stops_at_ten_pages(gw, mocked):
    path = f"/repos/nightscout/Trio/commits/{SHA}"
    serve_pages(mocked, path, [{**commit_json(), "files": [file_json()]}] * 15)
    diff = gw.commit_diff(REPO, SHA)
    assert len(mocked.calls) == 10
    assert diff.files.complete is False


def test_compare_files_say_incomplete_at_githubs_cut(gw, mocked):
    files = [file_json(f"f{n}") for n in range(300)]
    mocked.get(f"{BASE}/compare/{SHA}...{SHA2}", json={"files": files})
    result = gw.compare_files(REPO, SHA, SHA2)
    assert (len(result.files), result.complete) == (300, False)


def test_compare_files_under_the_cut_are_complete(gw, mocked):
    mocked.get(f"{BASE}/compare/{SHA}...{SHA2}", json={"files": [file_json()]})
    result = gw.compare_files(REPO, SHA, SHA2)
    assert (len(result.files), result.complete) == (1, True)
    assert mocked.calls[0].request.params["per_page"] == "1"


def test_compare_files_read_one_page_whatever_the_commits(gw, mocked):
    """Later pages of a comparison hold more commits and no files."""
    path = f"{BASE}/compare/{SHA}...{SHA2}"
    following = (
        f'<https://api.github.com/repos/nightscout/Trio/compare/{SHA}...{SHA2}?page=2>; rel="next"'
    )
    mocked.get(path, json={"files": [file_json()]}, headers={"Link": following})
    result = gw.compare_files(REPO, SHA, SHA2)
    assert (len(result.files), len(mocked.calls)) == (1, 1)


# ---------------------------------------------------------------- checks


def check_run(run_id, name="build", **extra):
    row = {
        "id": run_id,
        "name": name,
        "status": "completed",
        "conclusion": "failure",
        "started_at": "2026-11-20T10:00:00Z",
        "completed_at": "2026-11-20T10:05:00Z",
        "html_url": f"https://github.com/{REPO}/actions/runs/55/job/{run_id}",
        "app": {"slug": "github-actions", "name": "GitHub Actions"},
        "check_suite": {"id": 700},
        "output": {"title": "2 errors", "annotations_count": 2},
    }
    row.update(extra)
    return row


def mock_checks(mocked, runs=None, workflow_runs=None, statuses=None):
    mocked.get(
        f"{BASE}/commits/{SHA}/check-runs",
        json={"total_count": len(runs or []), "check_runs": runs or []},
    )
    mocked.get(f"{BASE}/actions/runs", json={"workflow_runs": workflow_runs or []})
    mocked.get(
        f"{BASE}/commits/{SHA}/status", json={"state": "pending", "statuses": statuses or []}
    )


def test_commit_checks_map_runs_workflows_and_statuses(gw, mocked):
    queued = check_run(2, "lint", status="queued", conclusion=None, started_at=None)
    queued["completed_at"] = None
    queued["check_suite"] = {"id": 701}
    external = check_run(
        3,
        "deploy",
        conclusion="success",
        app={"slug": "some-ci", "name": "Some CI"},
        html_url="https://evil.example/x",
        output={"title": None, "annotations_count": 0},
    )
    mock_checks(
        mocked,
        runs=[check_run(1), queued, external],
        workflow_runs=[
            {"id": 55, "name": "Build and test", "check_suite_id": 700, "status": "completed"},
            {"id": 56, "name": "Lint", "check_suite_id": 701, "status": "queued"},
        ],
        statuses=[
            {
                "context": "ci/legacy",
                "state": "success",
                "description": "passed",
                "target_url": "https://ci.example.org/job/1",
                "updated_at": "2026-11-20T10:06:00Z",
            }
        ],
    )
    checks = gw.commit_checks(REPO, SHA)
    one, two, three = checks.runs
    assert (one.id, one.name, one.workflow, one.is_actions) == (1, "build", "Build and test", True)
    assert (one.status, one.conclusion, one.annotation_count, one.title) == (
        "completed",
        "failure",
        2,
        "2 errors",
    )
    assert one.started_at == when("2026-11-20T10:00:00+00:00")
    assert one.html_url == f"https://github.com/{REPO}/actions/runs/55/job/1"
    assert (two.status, two.conclusion, two.workflow) == ("queued", "", "Lint")
    assert two.started_at is None
    assert (three.workflow, three.is_actions) == ("Some CI", False)
    assert three.html_url == f"https://github.com/{REPO}/runs/3"  # built here, not taken
    assert three.title == ""
    (status,) = checks.statuses
    assert (status.context, status.state, status.target_url) == (
        "ci/legacy",
        "success",
        "https://ci.example.org/job/1",
    )
    assert (checks.awaiting_approval, checks.approval_url) == (0, "")
    first = mocked.calls[0].request
    assert first.params["filter"] == "latest"
    assert first.params["per_page"] == "100"


def test_checks_waiting_for_a_maintainer_to_approve(gw, mocked):
    mock_checks(
        mocked,
        workflow_runs=[
            {
                "id": 61,
                "name": "CI",
                "check_suite_id": 1,
                "status": "completed",
                "conclusion": "success",
            },
            {
                "id": 62,
                "name": "CI",
                "check_suite_id": 2,
                "status": "completed",
                "conclusion": "action_required",
            },
            {
                "id": 63,
                "name": "Docs",
                "check_suite_id": 3,
                "status": "action_required",
                "conclusion": None,
            },
        ],
    )
    checks = gw.commit_checks(REPO, SHA)
    assert checks.awaiting_approval == 2
    assert checks.approval_url == f"https://github.com/{REPO}/actions/runs/62"


def test_commit_checks_follow_up_to_three_pages_of_runs(gw, mocked):
    path = f"/repos/nightscout/Trio/commits/{SHA}/check-runs"
    serve_pages(mocked, path, [[check_run(n)] for n in range(1, 6)], key="check_runs")
    mocked.get(f"{BASE}/actions/runs", json={"workflow_runs": []})
    mocked.get(f"{BASE}/commits/{SHA}/status", json={"statuses": []})
    checks = gw.commit_checks(REPO, SHA)
    assert [r.id for r in checks.runs] == [1, 2, 3]


def test_workflow_runs_or_statuses_that_cannot_be_read_do_not_hide_the_checks(gw, mocked):
    mocked.get(f"{BASE}/commits/{SHA}/check-runs", json={"check_runs": [check_run(1)]})
    mocked.get(f"{BASE}/actions/runs", status=403)
    mocked.get(f"{BASE}/commits/{SHA}/status", status=404)
    checks = gw.commit_checks(REPO, SHA)
    assert [r.workflow for r in checks.runs] == ["GitHub Actions"]
    assert (checks.statuses, checks.awaiting_approval) == ((), 0)


def test_checks_the_app_cannot_read_are_not_found(gw, mocked):
    mocked.get(f"{BASE}/commits/{SHA}/check-runs", status=404)
    with pytest.raises(NotFound):
        gw.commit_checks(REPO, SHA)


def test_a_check_in_the_wrong_shape_is_unavailable(gw, mocked):
    mock_checks(mocked, runs=[{"name": "no id"}])
    with pytest.raises(GitHubUnavailable):
        gw.commit_checks(REPO, SHA)


def test_annotations_map(gw, mocked):
    mocked.get(
        f"{BASE}/check-runs/12/annotations",
        json=[
            {
                "path": "app/a.swift",
                "start_line": 4,
                "end_line": 6,
                "annotation_level": "failure",
                "message": "Cannot find x",
                "title": None,
            },
            {
                "path": "b",
                "start_line": 1,
                "end_line": 1,
                "annotation_level": "odd",
                "message": "m",
            },
        ],
    )
    first, second = gw.check_annotations(REPO, 12)
    assert (first.path, first.start_line, first.end_line, first.level) == (
        "app/a.swift",
        4,
        6,
        "failure",
    )
    assert (first.message, first.title) == ("Cannot find x", "")
    assert second.level == "notice"
    assert mocked.calls[0].request.params["per_page"] == "50"


def test_job_steps_map(gw, mocked):
    mocked.get(
        f"{BASE}/actions/jobs/9",
        json={
            "steps": [
                {
                    "name": "Set up job",
                    "status": "completed",
                    "conclusion": "success",
                    "number": 1,
                    "started_at": "2026-11-20T10:00:00Z",
                    "completed_at": "2026-11-20T10:00:05Z",
                },
                {"name": "Build", "status": "in_progress", "conclusion": None, "number": 2},
            ]
        },
    )
    done, running = gw.job_steps(REPO, 9)
    assert (done.number, done.name, done.status, done.conclusion) == (
        1,
        "Set up job",
        "completed",
        "success",
    )
    assert done.completed_at == when("2026-11-20T10:00:05+00:00")
    assert (running.status, running.conclusion, running.started_at) == ("in_progress", "", None)


def test_job_steps_of_a_job_with_none_are_empty(gw, mocked):
    mocked.get(f"{BASE}/actions/jobs/9", json={"id": 9})
    assert gw.job_steps(REPO, 9) == []


# ---------------------------------------------------------------- job logs


def stamped(lines: list[str]) -> bytes:
    return "".join(
        f"2026-11-20T10:11:{n % 60:02d}.{n:07d}Z {line}\n" for n, line in enumerate(lines)
    ).encode()


def serve_log(mocked, body: bytes, status=200):
    mocked.get(f"{BASE}/actions/jobs/9/logs", status=302, headers={"Location": BLOB})
    mocked.get(BLOB, body=body, status=status)


def tail_of(gw, max_lines=joblog.TAIL_LINES):
    """The end of the log the Checks tab shows (pulls.joblog), from what the gateway read."""
    return joblog.tail(gw.job_log(REPO, 9), max_lines).text


def test_a_job_log_keeps_every_line_and_its_timestamp_and_takes_out_colour(gw, mocked):
    lines = [f"line {n}" for n in range(200)]
    lines[-2] = "\x1b[31;1merror:\x1b[0m something broke"
    serve_log(mocked, stamped(lines).replace(b"line 7\n", b"line 7\r\n"))
    log = gw.job_log(REPO, 9)
    assert log.cut is False and len(log.lines) == 200  # nothing after the last newline
    assert log.lines[0] == "2026-11-20T10:11:00.0000000Z line 0"
    assert log.lines[7] == "2026-11-20T10:11:07.0000007Z line 7"
    assert log.lines[-2] == "2026-11-20T10:11:18.0000198Z error: something broke"
    assert tail_of(gw, 3) == "line 197\nerror: something broke\nline 199"


def test_the_end_of_a_log_ends_at_the_last_error_not_the_clean_up(gw, mocked):
    lines = [
        "##[group]Run swiftlint",
        "Linting 3 files",
        "##[error]Process completed with exit code 2.",
    ]
    lines += ["Post job cleanup.", "[command]/usr/bin/git version", "Cleaning up orphan processes"]
    serve_log(mocked, stamped(lines))
    assert tail_of(gw, 2) == "Linting 3 files\n##[error]Process completed with exit code 2."
    assert joblog.tail(gw.job_log(REPO, 9), 2).start == 1  # where that is in the whole log


def test_the_end_of_a_log_without_an_error_ends_before_the_clean_up(gw, mocked):
    lines = ["Run tests", "All 12 passed", "", "Post job cleanup.", "Cleaning up orphan processes"]
    serve_log(mocked, stamped(lines))
    assert tail_of(gw, 5) == "Run tests\nAll 12 passed"


def test_the_end_of_a_log_is_eighty_lines(gw, mocked):
    serve_log(mocked, stamped([f"l{n}" for n in range(100)]))
    tail = tail_of(gw)
    assert tail.split("\n")[0] == "l20"
    assert len(tail.split("\n")) == 80


def test_a_job_log_sends_the_token_to_the_api_only(gw, mocked):
    serve_log(mocked, stamped(["a"]))
    gw.job_log(REPO, 9)
    assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert "Authorization" not in mocked.calls[1].request.headers


def test_a_job_log_keeps_only_the_end_of_a_big_log(gw, mocked):
    with mock.patch.object(pulls_module, "LOG_KEEP_BYTES", 200):
        serve_log(mocked, stamped([f"row number {n}" for n in range(500)]))
        log = gw.job_log(REPO, 9)
    assert log.cut is True
    assert log.lines[-1].endswith("Z row number 499")
    assert 1 < len(log.lines) < 20
    assert all(line[:2] == "20" for line in log.lines)  # no half line at the start
    lines = joblog.tail(log, 1000).text.split("\n")
    assert all(line.startswith("row number ") for line in lines)


def test_a_job_log_stops_reading_a_huge_log(gw, mocked):
    with (
        mock.patch.object(pulls_module, "LOG_READ_LIMIT", 300),
        mock.patch("github.client.CHUNK", 100),
    ):
        serve_log(mocked, stamped([f"row {n}" for n in range(500)]))
        log = gw.job_log(REPO, 9)
    assert log is not None
    assert not any("row 499" in line for line in log.lines)  # only what was read before it stopped


@pytest.mark.parametrize("status", [404, 410])
def test_a_job_with_no_log_is_none(gw, mocked, status):
    mocked.get(f"{BASE}/actions/jobs/9/logs", status=status)
    assert gw.job_log(REPO, 9) is None


def test_a_log_that_has_expired_after_the_redirect_is_none(gw, mocked):
    serve_log(mocked, b"", status=404)
    assert gw.job_log(REPO, 9) is None


def test_a_log_redirect_to_an_ip_address_is_refused(gw, mocked):
    mocked.get(
        f"{BASE}/actions/jobs/9/logs", status=302, headers={"Location": "https://10.0.0.1/log"}
    )
    with pytest.raises(GitHubUnavailable):
        gw.job_log(REPO, 9)


def test_a_log_download_that_fails_is_unavailable(gw, mocked):
    serve_log(mocked, b"", status=500)
    with pytest.raises(GitHubUnavailable):
        gw.job_log(REPO, 9)


def test_the_signed_log_address_stays_out_of_the_logs(gw, mocked, caplog):
    caplog.set_level("DEBUG")
    serve_log(mocked, stamped(["a"]))
    gw.job_log(REPO, 9)
    assert "SIGNED-SECRET" not in caplog.text
    assert TOKEN not in caplog.text
    assert "[blob.example.net]" in caplog.text


def test_no_token_means_no_log(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = ""
    assert LiveGateway().job_log(REPO, 9) is None
    assert len(mocked.calls) == 0


# ---------------------------------------------------------------- errors, in every read

READS = {
    "pull_detail": lambda gw: gw.get_pull_detail(REPO, 7),
    "commits": lambda gw: gw.pull_commits(REPO, 7),
    "files": lambda gw: gw.pull_files(REPO, 7),
    "commit_diff": lambda gw: gw.commit_diff(REPO, SHA),
    "compare": lambda gw: gw.compare_files(REPO, SHA, SHA2),
    "checks": lambda gw: gw.commit_checks(REPO, SHA),
    "annotations": lambda gw: gw.check_annotations(REPO, 12),
    "steps": lambda gw: gw.job_steps(REPO, 9),
}
REST_URLS = {
    "pull_detail": f"{BASE}/pulls/7",
    "commits": f"{BASE}/pulls/7/commits",
    "files": f"{BASE}/pulls/7/files",
    "commit_diff": f"{BASE}/commits/{SHA}",
    "compare": f"{BASE}/compare/{SHA}...{SHA2}",
    "checks": f"{BASE}/commits/{SHA}/check-runs",
    "annotations": f"{BASE}/check-runs/12/annotations",
    "steps": f"{BASE}/actions/jobs/9",
}
GRAPHQL_READS = {
    "timeline": lambda gw: gw.pull_timeline(REPO, 7),
    "threads": lambda gw: gw.review_threads(REPO, 7),
    "rows": lambda gw: gw.row_facts(REPO),
}


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("status", [404, 403])
def test_a_missing_or_forbidden_read_is_not_found(gw, mocked, name, status):
    mocked.get(REST_URLS[name], status=status, json={"message": "SECRET-BODY"})
    with pytest.raises(NotFound) as raised:
        READS[name](gw)
    assert "SECRET-BODY" not in str(raised.value)


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_server_error_is_unavailable(gw, mocked, name, status):
    mocked.get(REST_URLS[name], status=status, body="SECRET-BODY")
    with pytest.raises(GitHubUnavailable) as raised:
        READS[name](gw)
    assert "SECRET-BODY" not in str(raised.value)


@pytest.mark.parametrize("name", READS)
def test_a_reply_that_is_not_json_is_unavailable(gw, mocked, name):
    mocked.get(REST_URLS[name], body="<html>nope</html>")
    with pytest.raises(GitHubUnavailable):
        READS[name](gw)


@pytest.mark.parametrize("name", READS)
def test_a_reply_in_the_wrong_shape_is_unavailable(gw, mocked, name):
    mocked.get(REST_URLS[name], json="surprise")
    mocked.get(f"{BASE}/actions/runs", json="surprise")
    mocked.get(f"{BASE}/commits/{SHA}/status", json="surprise")
    with pytest.raises(GitHubUnavailable):
        READS[name](gw)


@pytest.mark.parametrize("name", GRAPHQL_READS)
def test_graphql_reads_report_server_errors_and_bad_json(gw, mocked, name):
    mocked.post(GRAPHQL, status=502)
    with pytest.raises(GitHubUnavailable):
        GRAPHQL_READS[name](gw)
    mocked.replace(responses.POST, GRAPHQL, body="not json")
    with pytest.raises(GitHubUnavailable):
        GRAPHQL_READS[name](gw)


@pytest.mark.parametrize("name", GRAPHQL_READS)
def test_graphql_reads_not_found(gw, mocked, name):
    mocked.post(GRAPHQL, json={"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]})
    with pytest.raises(NotFound):
        GRAPHQL_READS[name](gw)


@pytest.mark.parametrize("name", READS)
def test_a_connection_failure_is_unavailable(gw, mocked, name):
    mocked.get(REST_URLS[name], body=requests.ConnectionError("boom"))
    with pytest.raises(GitHubUnavailable):
        READS[name](gw)


def test_a_rate_limit_is_unavailable(gw, mocked):
    mocked.get(f"{BASE}/pulls/7/commits", status=403, headers={"X-RateLimit-Remaining": "0"})
    with pytest.raises(GitHubUnavailable):
        gw.pull_commits(REPO, 7)


# ---------------------------------------------------------------- nothing unchecked is sent

BAD_NUMBERS = [0, -1, True, False, None, "7", 1.5, "1/../x"]
BAD_SHAS = [
    "",
    "a" * 39,
    "a" * 41,
    "A" * 40,
    "g" * 40,
    "../" + "a" * 37,
    SHA + "/../x",
    SHA + "?x=1",
    None,
    7,
    "main",
]
BAD_NAMES = ["../x", "a/b", "%2e%2e", "x?y", "x#y", "x y", "x\n", "..", ".", "", "é"]


def every_read(gw, name=REPO, number=7, sha=SHA, other=SHA2, ident=9):
    return [
        lambda: gw.get_pull_detail(name, number),
        lambda: gw.pull_timeline(name, number),
        lambda: gw.pull_commits(name, number),
        lambda: gw.pull_files(name, number),
        lambda: gw.commit_diff(name, sha),
        lambda: gw.compare_files(name, sha, other),
        lambda: gw.compare_files(name, other, sha),
        lambda: gw.review_threads(name, number),
        lambda: gw.commit_checks(name, sha),
        lambda: gw.check_annotations(name, ident),
        lambda: gw.job_steps(name, ident),
        lambda: gw.job_log(name, ident),
        lambda: gw.row_facts(name),
    ]


def refused(gw, mocked, calls):
    for call in calls:
        with pytest.raises(NotFound):
            call()
    assert len(mocked.calls) == 0


@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_a_bad_number_or_id_is_refused_before_any_request(gw, mocked, bad):
    calls = [
        lambda: gw.get_pull_detail(REPO, bad),
        lambda: gw.pull_timeline(REPO, bad),
        lambda: gw.pull_commits(REPO, bad),
        lambda: gw.pull_files(REPO, bad),
        lambda: gw.review_threads(REPO, bad),
        lambda: gw.check_annotations(REPO, bad),
        lambda: gw.job_steps(REPO, bad),
        lambda: gw.job_log(REPO, bad),
    ]
    refused(gw, mocked, calls)


@pytest.mark.parametrize("bad", BAD_SHAS)
def test_a_bad_sha_is_refused_before_any_request(gw, mocked, bad):
    calls = [
        lambda: gw.commit_diff(REPO, bad),
        lambda: gw.compare_files(REPO, bad, SHA),
        lambda: gw.compare_files(REPO, SHA, bad),
        lambda: gw.commit_checks(REPO, bad),
    ]
    refused(gw, mocked, calls)


@pytest.mark.parametrize("bad", BAD_NAMES)
def test_a_bad_repository_name_is_refused_before_any_request(gw, mocked, bad):
    for name in (f"{bad}/Trio", f"nightscout/{bad}"):
        refused(gw, mocked, every_read(gw, name=name))


def test_a_max_lines_that_is_not_a_number_still_reads_a_sane_tail(gw, mocked):
    serve_log(mocked, stamped([f"l{n}" for n in range(5)]))
    assert tail_of(gw, 0) == "l4"
    assert tail_of(gw, "80") == "l4"


# ---------------------------------------------------------------- media

IMAGE = "https://private-user-images.githubusercontent.com/1/abc.png?jwt=SIGNED-SECRET"
CAMO = "https://camo.githubusercontent.com/abcdef"
PNG = b"\x89PNG" + b"x" * 100


def media_headers(call) -> dict:
    return dict(call.request.headers)


def test_media_fetch_is_refused_for_a_host_that_is_not_listed(gw, mocked):
    for url in (
        "https://evil.example/a.png",
        "http://camo.githubusercontent.com/a",
        "https://github.com/nightscout/Trio/raw/dev/a.png",
        "https://user:pw@camo.githubusercontent.com/a",
        "file:///etc/passwd",
        "",
    ):
        with pytest.raises(NotFound):
            gw.fetch_media(url)
    assert len(mocked.calls) == 0


def test_media_comes_back_with_type_length_and_chunks(gw, mocked):
    mocked.get(
        IMAGE,
        body=PNG,
        content_type="image/PNG; charset=binary",
        headers={"Content-Length": str(len(PNG))},
    )
    media = gw.fetch_media(IMAGE)
    assert (media.status, media.content_type, media.length) == (200, "image/png", len(PNG))
    assert media.content_range == ""
    assert b"".join(media.chunks) == PNG


def test_media_fetch_sends_no_credential_and_never_uses_the_api_session(gw, mocked):
    mocked.get(IMAGE, body=PNG, content_type="image/png")
    gw.fetch_media(IMAGE).close()
    sent = media_headers(mocked.calls[0])
    assert "Authorization" not in sent
    assert "Cookie" not in sent
    assert "X-GitHub-Api-Version" not in sent
    assert TOKEN not in str(sent)
    assert mocked.calls[0].request.url == IMAGE


def test_media_redirects_carry_no_credential_either_and_cookies_are_not_kept(gw, mocked):
    mocked.get(
        "https://github.com/user-attachments/assets/1234-abcd",
        status=302,
        headers={
            "Location": IMAGE,
            "Set-Cookie": "_gh_sess=SESSIONSECRET; Path=/",
        },
    )
    mocked.get(IMAGE, body=PNG, content_type="image/png")
    media = gw.fetch_media("https://github.com/user-attachments/assets/1234-abcd")
    assert b"".join(media.chunks) == PNG
    assert len(mocked.calls) == 2
    for call in mocked.calls:
        sent = media_headers(call)
        assert "Authorization" not in sent
        assert "Cookie" not in sent


def test_a_redirect_to_a_host_that_is_not_listed_is_refused(gw, mocked):
    mocked.get(CAMO, status=302, headers={"Location": "https://evil.example/a.png"})
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)
    assert len(mocked.calls) == 1


@pytest.mark.parametrize(
    "target",
    [
        "http://camo.githubusercontent.com/b",
        "https://github.com/user-attachments/assets/1234",
        "https://localhost/a.png",
    ],
)
def test_a_redirect_must_meet_the_redirect_rules(gw, mocked, target):
    mocked.get(CAMO, status=302, headers={"Location": target})
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)


def test_a_redirect_to_the_asset_bucket_is_followed(gw, mocked):
    bucket = "https://github-production-user-asset-6210df.s3.amazonaws.com/1/a.png?X-Amz=SIGNED"
    mocked.get(CAMO, status=302, headers={"Location": bucket})
    mocked.get(bucket, body=PNG, content_type="image/png")
    assert b"".join(gw.fetch_media(CAMO).chunks) == PNG


def test_at_most_three_redirects_are_followed(gw, mocked):
    hops = [f"https://camo.githubusercontent.com/{n}" for n in range(5)]
    for here, there in itertools.pairwise(hops):
        mocked.get(here, status=302, headers={"Location": there})
    with pytest.raises(NotFound):
        gw.fetch_media(hops[0])
    assert len(mocked.calls) == 4  # the first request and three redirects


def test_three_redirects_are_allowed(gw, mocked):
    hops = [f"https://camo.githubusercontent.com/{n}" for n in range(4)]
    for here, there in itertools.pairwise(hops):
        mocked.get(here, status=302, headers={"Location": there})
    mocked.get(hops[-1], body=PNG, content_type="image/png")
    assert b"".join(gw.fetch_media(hops[0]).chunks) == PNG


def test_a_relative_redirect_is_resolved_and_checked(gw, mocked):
    mocked.get(CAMO, status=302, headers={"Location": "/elsewhere"})
    mocked.get("https://camo.githubusercontent.com/elsewhere", body=PNG, content_type="image/png")
    assert b"".join(gw.fetch_media(CAMO).chunks) == PNG


@pytest.mark.parametrize(
    "content_type",
    ["image/svg+xml", "text/html", "application/octet-stream", "image/x-icon", ""],
)
def test_a_type_that_is_not_an_image_or_video_is_not_found(gw, mocked, content_type):
    mocked.get(CAMO, body=b"<svg/>", content_type=content_type or None)
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)


@pytest.mark.parametrize(
    "content_type", ["video/mp4", "video/quicktime", "video/webm", "image/gif", "image/webp"]
)
def test_every_listed_type_passes(gw, mocked, content_type):
    mocked.get(CAMO, body=PNG, content_type=content_type)
    media = gw.fetch_media(CAMO)
    assert media.content_type == content_type
    media.close()


def test_a_declared_length_over_the_cap_is_not_found(gw, mocked):
    mocked.get(
        CAMO, body=b"x", content_type="image/png", headers={"Content-Length": str(15 * 1024**2 + 1)}
    )
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)


def test_videos_may_be_larger_than_images(gw, mocked):
    mocked.get(
        CAMO,
        body=b"x",
        content_type="video/mp4",
        headers={"Content-Length": str(15 * 1024**2 + 1)},
    )
    assert gw.fetch_media(CAMO).length == 15 * 1024**2 + 1
    mocked.replace(
        responses.GET,
        CAMO,
        body=b"x",
        content_type="video/mp4",
        headers={"Content-Length": str(100 * 1024**2 + 1)},
    )
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)


def test_a_host_that_sends_more_than_the_cap_is_cut_off(gw, mocked):
    with (
        mock.patch.object(pulls_module, "MEDIA_CAP_IMAGE", 10),
        mock.patch.object(pulls_module, "CHUNK", 4),
    ):
        mocked.get(CAMO, body=b"x" * 40, content_type="image/png", headers={"Content-Length": "5"})
        received = b"".join(gw.fetch_media(CAMO).chunks)
    assert 0 < len(received) <= 10


def test_a_range_is_passed_on_and_a_206_keeps_its_content_range(gw, mocked):
    mocked.get(
        CAMO,
        status=206,
        body=b"y" * 50,
        content_type="video/mp4",
        headers={"Content-Range": "bytes 0-49/1000", "Content-Length": "50"},
    )
    media = gw.fetch_media(CAMO, "bytes=0-49")
    assert mocked.calls[0].request.headers["Range"] == "bytes=0-49"
    assert (media.status, media.content_range, media.length) == (206, "bytes 0-49/1000", 50)
    assert len(b"".join(media.chunks)) == 50


def test_a_range_that_is_not_a_single_byte_range_is_not_passed_on(gw, mocked):
    mocked.get(CAMO, body=PNG, content_type="image/png")
    gw.fetch_media(CAMO, "bytes=0-5,10-20").close()
    gw.fetch_media(CAMO, "items=1-2\r\nX: y").close()
    assert all("Range" not in call.request.headers for call in mocked.calls)


def test_a_range_is_kept_across_a_redirect(gw, mocked):
    mocked.get(CAMO, status=302, headers={"Location": IMAGE})
    mocked.get(IMAGE, status=206, body=b"z", content_type="image/png")
    gw.fetch_media(CAMO, "bytes=5-").close()
    assert mocked.calls[1].request.headers["Range"] == "bytes=5-"


def test_a_content_range_on_a_200_or_in_a_bad_form_is_dropped(gw, mocked):
    mocked.get(CAMO, body=PNG, content_type="image/png", headers={"Content-Range": "bytes 0-1/2"})
    assert gw.fetch_media(CAMO).content_range == ""
    mocked.replace(
        responses.GET,
        CAMO,
        status=206,
        body=PNG,
        content_type="image/png",
        headers={"Content-Range": "<script>"},
    )
    assert gw.fetch_media(CAMO, "bytes=0-1").content_range == ""


@pytest.mark.parametrize("status", [404, 403, 410, 416, 301])
def test_media_that_is_missing_is_not_found(gw, mocked, status):
    mocked.get(CAMO, status=status)
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)


def test_a_media_host_that_is_down_is_unavailable(gw, mocked):
    mocked.get(CAMO, status=503)
    with pytest.raises(GitHubUnavailable):
        gw.fetch_media(CAMO)
    mocked.replace(responses.GET, CAMO, body=requests.Timeout("slow"))
    with pytest.raises(GitHubUnavailable):
        gw.fetch_media(CAMO)


def test_closing_media_closes_the_response(gw, mocked):
    mocked.get(CAMO, body=PNG, content_type="image/png")
    media = gw.fetch_media(CAMO)
    media.close()
    assert list(media.chunks) == []  # nothing left to read


def test_only_the_host_of_a_media_address_is_logged(gw, mocked, caplog):
    caplog.set_level("DEBUG")
    mocked.get(IMAGE, body=PNG, content_type="image/png")
    mocked.get(CAMO, status=404)
    gw.fetch_media(IMAGE).close()
    with pytest.raises(NotFound):
        gw.fetch_media(CAMO)
    assert "[private-user-images.githubusercontent.com]" in caplog.text
    for secret in ("SIGNED-SECRET", "jwt", "abc.png", "abcdef", TOKEN):
        assert secret not in caplog.text


def test_media_works_with_no_token_configured(settings, mocked):
    settings.LOCAL_MODE = "live-read"
    settings.GITHUB_TOKEN = ""
    mocked.get(CAMO, body=PNG, content_type="image/png")
    assert b"".join(LiveGateway().fetch_media(CAMO).chunks) == PNG
