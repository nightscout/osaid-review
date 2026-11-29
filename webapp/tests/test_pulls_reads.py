"""How often a pull request's page asks GitHub for the pull request itself
(GET /repos/{owner}/{repo}/pulls/{number}), counted on canned HTTP (`responses`): no network.

The live gateway reads the data, as in live-read local mode; who the person is comes from the
invented fixtures. Each tab reads the pull request once per load, also once the saved copy is
older than PULLS_FRESH_SECONDS: the read that brings the saved copy up to date is the one the
page shows."""

import json
import re
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import responses
from django.core.cache.backends import base as cache_base
from django.core.cache.backends import locmem

from github import CompositeGateway, personal
from github.live import LiveGateway
from pulls.models import PullRequest, Repository
from tests.conftest import make_gateway
from tests.pulls_helpers import local_identities, post
from tests.runs_helpers import DEPLOYED

TOKEN = "ghp_INVENTEDTOKENFORTESTS1234567890"
REPO = "nightscout/Trio"  # the root of the run tests' small project
REPO_ID = 4242  # invented: GitHub's id for it, in its answers
PULL_PATH = f"/repos/{REPO}/pulls/7"
ETAG = 'W/"pull-7"'
TABS = ("", "commits/", "testing/")
SHA = "a" * 40
PULL_JSON = {
    "number": 7,
    "title": "Add a thing",
    "body": "Adds a thing.",
    "body_html": "<p>Adds a thing.</p>",
    "user": {"login": "example-dev"},
    "author_association": "MEMBER",
    "draft": False,
    "head": {"ref": "thing", "sha": SHA, "repo": {"full_name": REPO}},
    "base": {"ref": "dev", "repo": {"full_name": REPO, "id": REPO_ID}},
    "labels": [],
    "updated_at": "2026-11-20T10:30:00Z",
    "created_at": "2026-11-18T09:00:00Z",
    "html_url": f"https://github.com/{REPO}/pull/7",
    "state": "open",
    "merged_at": None,
    "closed_at": None,
    "additions": 12,
    "deletions": 3,
    "changed_files": 2,
    "commits": 1,
    "comments": 0,
    "review_comments": 0,
}
REPO_JSON = {
    "id": REPO_ID,
    "full_name": REPO,
    "private": False,
    "fork": False,
    "default_branch": "dev",
    "html_url": f"https://github.com/{REPO}",
    "owner": {"login": "nightscout"},
}


class CacheClock:
    """The clock Django's in-memory cache goes by (both where an entry's end is set and where
    it is compared), moved only when told."""

    def __init__(self, monkeypatch):
        self.offset = 0.0
        fake = SimpleNamespace(time=lambda: time.time() + self.offset)
        monkeypatch.setattr(locmem, "time", fake)
        monkeypatch.setattr(cache_base, "time", fake)

    def advance(self, seconds: float) -> None:
        self.offset += seconds


class FakeGitHub:
    """Answers the reads a tab makes of one repository, and keeps every request. The pull
    request answers 304 to its own ETag, as GitHub does."""

    def __init__(self, mocked):
        self.requests: list[tuple[str, str, bool]] = []  # (method, path, conditional)
        mocked.add_callback(responses.GET, re.compile(r"https://api\.github\.com/.*"), self.get)
        mocked.add_callback(responses.POST, "https://api.github.com/graphql", self.graphql)

    def get(self, request):
        path = urlsplit(request.url).path
        conditional = "If-None-Match" in request.headers
        self.requests.append(("GET", path, conditional))
        if path == f"/repos/{REPO}":
            return 200, {}, json.dumps(REPO_JSON)
        if path == PULL_PATH:
            if request.headers.get("If-None-Match") == ETAG:
                return 304, {}, ""
            return 200, {"ETag": ETAG}, json.dumps(PULL_JSON)
        answers = {
            f"/repos/{REPO}/pulls/7/commits": [],
            f"/repos/{REPO}/commits/{SHA}/check-runs": {"total_count": 0, "check_runs": []},
            f"/repos/{REPO}/actions/runs": {"total_count": 0, "workflow_runs": []},
            f"/repos/{REPO}/commits/{SHA}/status": {"state": "success", "statuses": []},
        }
        if path in answers:
            return 200, {}, json.dumps(answers[path])
        return 404, {}, json.dumps({"message": "Not Found"})

    def graphql(self, request):
        self.requests.append(("POST", "/graphql", False))
        return 502, {}, ""  # the conversation is not what is counted here

    def pull_reads(self) -> list[bool]:
        """One entry per read of the pull request: whether it was conditional."""
        return [conditional for _, path, conditional in self.requests if path == PULL_PATH]

    def clear(self) -> None:
        self.requests.clear()


@pytest.fixture
def github(settings, monkeypatch, local_mode, use_gateway, use_registry):
    """Live-read local mode with a personal token (no `gh` is ever asked), signed in as the
    first invented person, the run tests' small project, and GitHub canned."""
    settings.LOCAL_GITHUB_AUTH = ""
    settings.GITHUB_TOKEN = TOKEN
    monkeypatch.setattr(personal.shutil, "which", lambda name: None)
    local_mode("live-read")
    use_registry(DEPLOYED)
    use_gateway(CompositeGateway(LiveGateway(), make_gateway(**local_identities())))
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mocked:
        yield FakeGitHub(mocked)


@pytest.mark.parametrize("tab", TABS)
def test_a_tab_reads_the_pull_request_once_cold_and_once_past_the_freshness_window(
    local_client, github, clock, monkeypatch, tab
):
    cache_clock = CacheClock(monkeypatch)
    path = f"/pr/{REPO}/7/{tab}"
    assert local_client.get(path).status_code == 200
    assert github.pull_reads() == [False]  # first sight: one read, which saves it
    assert PullRequest.objects.get(number=7).title == "Add a thing"

    # Past the window: the saved copy is old (180 s) and the page's own copy of GitHub's answer
    # (60 s) has gone, while the ETag (240 s) is still kept
    github.clear()
    clock.advance(181)
    cache_clock.advance(181)
    assert local_client.get(path).status_code == 200
    assert github.pull_reads() == [True]  # one conditional read, which GitHub answers 304
    pr = PullRequest.objects.get(number=7)
    assert pr.seen_at == clock.current  # and the saved copy counts as fresh again


def test_within_the_window_a_tab_reads_the_pull_request_at_most_once(local_client, github, clock):
    local_client.get(f"/pr/{REPO}/7/")
    github.clear()
    clock.advance(30)
    local_client.get(f"/pr/{REPO}/7/commits/")
    assert github.pull_reads() == []  # the page's copy of GitHub's answer is still good


def test_the_start_asks_github_however_fresh_the_pages_copy(local_client, github):
    """The start's read is never answered from the copy the page keeps: GitHub is asked, and
    with the ETag can only answer "unchanged". The repository is read again too, rather than
    taken from its 24-hour copy."""
    assert local_client.get(f"/pr/{REPO}/7/testing/").status_code == 200
    github.clear()
    response = post(local_client, f"/pr/{REPO}/7/test/start/", project="demo", strategy="s")
    assert response.status_code == 302
    assert github.pull_reads() == [True]
    assert [path for _, path, _ in github.requests if path == f"/repos/{REPO}"] == [
        f"/repos/{REPO}"
    ]


def test_the_page_learns_the_repositorys_id_from_what_it_reads_anyway(local_client, github):
    """GitHub's id for the repository comes with the repository and the pull request: knowing
    it costs no request of its own, and the page reads what it read before."""
    assert local_client.get(f"/pr/{REPO}/7/").status_code == 200
    assert Repository.objects.get(full_name=REPO).github_id == REPO_ID
    paths = [path for _, path, _ in github.requests]
    assert paths.count(f"/repos/{REPO}") == 1 and github.pull_reads() == [False]
    assert not [p for p in paths if p.startswith("/repositories/")]
