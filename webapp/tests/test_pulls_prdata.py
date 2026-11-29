"""What the tabs read from GitHub: once per request, briefly across requests, never an error."""

from datetime import UTC, datetime

import pytest

from github import GitHubUnavailable, NotFound
from github.fixtures import simulate_outage
from github.gateway import Commit
from osaid_review.localmode import OFFLINE
from pulls.models import PullRequest, Repository
from pulls.prdata import PullData
from tests.pulls_helpers import Spy, hand_gateway

REPO, NUMBER = "jwoglom/TandemKit", 9004
NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(hand_gateway()))


def pull_of(spy, number=NUMBER) -> PullRequest:
    info = spy.inner.get_pull(REPO, number)
    return PullRequest(repository=Repository(full_name=REPO), number=number, head_sha=info.head_sha)


@pytest.fixture
def keeping(settings):
    settings.LOCAL_MODE = None  # the real (caching) behaviour
    return settings


@pytest.fixture
def offline(settings):
    settings.LOCAL_MODE = OFFLINE
    return settings


def test_a_read_is_made_once_per_request(spy, keeping):
    data = PullData(pull_of(spy), spy)
    assert data.detail() is data.detail()
    assert data.timeline() is data.timeline()
    assert spy.count("get_pull_detail") == 1 and spy.count("pull_timeline") == 1
    assert data.head_checks() is data.checks(data.pr.head_sha)
    assert spy.count("commit_checks") == 1


def test_the_answer_is_kept_for_the_next_request(spy, keeping):
    pr = pull_of(spy)
    first = PullData(pr, spy).detail()
    second = PullData(pr, spy).detail()
    assert first == second and first is not None
    assert spy.count("get_pull_detail") == 1
    # a different pull request, or a different read, is its own entry
    PullData(pr, spy).commits()
    PullData(pr, spy).commits()
    assert spy.count("pull_commits") == 1
    other = PullRequest(repository=Repository(full_name=REPO), number=9003, head_sha="0" * 40)
    PullData(other, spy).detail()
    assert spy.count("get_pull_detail") == 2


def test_the_commits_are_kept_per_head_commit(spy, keeping):
    pr = pull_of(spy)
    PullData(pr, spy).commits()
    moved = PullRequest(repository=Repository(full_name=REPO), number=NUMBER, head_sha="f" * 40)
    PullData(moved, spy).commits()
    assert spy.count("pull_commits") == 2


def test_offline_mode_keeps_nothing_between_requests_only_within_one(spy, offline):
    pr = pull_of(spy)
    data = PullData(pr, spy)
    data.detail()
    data.detail()
    assert spy.count("get_pull_detail") == 1
    PullData(pr, spy).detail()
    assert spy.count("get_pull_detail") == 2


def test_an_outage_is_none_and_a_flag_not_an_error(spy, keeping):
    pr = pull_of(spy)
    simulate_outage(True)
    data = PullData(pr, spy)
    assert not data.unavailable
    assert data.detail() is None and data.timeline() is None and data.head_checks() is None
    assert data.unavailable
    # the failure is not kept: the next request asks again
    simulate_outage(False)
    again = PullData(pr, spy)
    assert again.detail() is not None and not again.unavailable


def test_a_failed_read_is_not_repeated_within_the_request(spy, offline):
    pr = pull_of(spy)
    simulate_outage(True)
    data = PullData(pr, spy)
    assert data.detail() is None and data.detail() is None
    assert spy.count("get_pull_detail") == 1


def test_not_found_is_none_without_the_notice(spy, keeping):
    gone = PullRequest(repository=Repository(full_name=REPO), number=424242, head_sha="a" * 40)
    data = PullData(gone, spy)
    assert data.detail() is None and data.timeline() is None
    assert data.checks("b" * 40) is None
    assert not data.unavailable


def test_every_read_comes_back_none_on_both_failures(spy, keeping):
    class Failing:
        def __init__(self, error):
            self.error = error

        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise self.error

            return fail

    def reads(data):
        return (
            data.detail,
            data.timeline,
            data.threads,
            data.commits,
            data.files,
            data.head_checks,
            lambda: data.commit_diff("a" * 40),
            lambda: data.compare("a" * 40, "b" * 40),
            lambda: data.annotations(1),
            lambda: data.steps(1),
            lambda: data.job_log(1),
        )

    for error, flag in ((GitHubUnavailable("down"), True), (NotFound("gone"), False)):
        data = PullData(pull_of(spy), Failing(error))
        assert all(read() is None for read in reads(data))
        assert data.unavailable is flag


# ---------------------------------------------------------------- find_commit


class Commits:
    """A gateway with a pull request's commits, two of which share their first seven digits."""

    SHAS = (
        "a17c3d0e5f6b8294c1d3a7e0b9f2c4d68e1a5b37",
        "1234567aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "1234567bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    )

    def pull_commits(self, repo, number):
        return [Commit(sha, "m", "x", "x", NOW, NOW, ()) for sha in self.SHAS]


def find(prefix):
    data = PullData(
        PullRequest(repository=Repository(full_name=REPO), number=1, head_sha="a" * 40), Commits()
    )
    found = data.find_commit(prefix)
    return found.sha if found else None


def test_a_commit_is_found_by_seven_or_more_hex_digits():
    full = Commits.SHAS[0]
    assert find(full) == full  # all forty
    assert find(full[:7]) == full and find(full[:12]) == full
    assert find(full[:7].upper()) == full  # as typed in an address
    assert find("a17c3d") is None  # six is too few
    assert find("") is None and find(None) is None


def test_a_prefix_that_is_not_one_commit_finds_nothing():
    assert find("1234567") is None  # two commits begin with it
    assert find("1234567a") == Commits.SHAS[1]  # more digits settle it
    assert find("ffffffff") is None  # none does
    assert find("a17c3dz") is None  # not hex
    assert find("a17c3d0" + "0" * 34) is None  # longer than a SHA
    assert find(Commits.SHAS[0] + "0") is None


def test_no_commits_to_search_finds_nothing(spy, keeping):
    pr = pull_of(spy)
    simulate_outage(True)
    assert PullData(pr, spy).find_commit("a17c3d0") is None


def test_the_hand_written_commits_are_found_by_their_short_name(spy, keeping):
    data = PullData(pull_of(spy), spy)
    found = data.find_commit("4d2e8f6")
    assert found is not None and found.message.startswith("Say “Waiting for pump”")


def test_after_one_failure_the_request_asks_github_nothing_more(spy, keeping):
    """A GitHub that hangs would otherwise cost a full timeout for every read on the page."""
    data = PullData(pull_of(spy), spy)
    simulate_outage(True)
    assert data.detail() is None and data.unavailable
    spy.reset()
    assert data.timeline() is None and data.commits() is None and data.head_checks() is None
    assert spy.calls == []
    simulate_outage(False)


def test_a_newer_head_on_github_moves_the_saved_copy_before_anything_keys_on_it(spy, db):
    from dataclasses import replace

    from pulls import sync

    info = spy.inner.get_pull(REPO, NUMBER)
    saved = sync.store_pull(replace(info, head_sha="0" * 40, state="closed"))
    data = PullData(saved, spy)
    data.detail()
    assert (saved.head_sha, saved.state) == (info.head_sha, info.state)
    assert PullRequest.objects.get(pk=saved.pk).head_sha == info.head_sha
    assert data.commits()[-1].sha == info.head_sha


def test_an_unsaved_pull_request_is_never_written(spy):
    pr = PullRequest(repository=Repository(full_name=REPO), number=NUMBER, head_sha="0" * 40)
    PullData(pr, spy).detail()  # no database access: this test has none
    assert pr.head_sha == "0" * 40
