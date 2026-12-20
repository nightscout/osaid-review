"""A pull request that leaves the open list: marked closed with its merge unknown, then read from
GitHub by housekeeping (pulls.closed), which says whether it was merged."""

import importlib
from dataclasses import replace

import pytest
from django.apps import apps as django_apps

from api.serializers import PullSerializer
from github import GitHubUnavailable
from pulls import closed, sync
from pulls.models import PullRequest, Repository
from tests.pulls_helpers import Spy, shipped_gateway

TRIO = "nightscout/Trio"


@pytest.fixture
def spy(db, use_gateway, clock):
    return use_gateway(Spy(shipped_gateway()))


def pr(number):
    return PullRequest.objects.get(repository__full_name=TRIO, number=number)


def close_on_github(gateway, number, *, merged):
    """GitHub closes (and maybe merges) one of Trio's pull requests: it leaves the open list."""
    for index, info in enumerate(gateway.pulls):
        if info.repo == TRIO and info.number == number:
            gateway.pulls[index] = replace(info, state="closed", merged=merged)
            return
    raise AssertionError(f"no {TRIO}#{number} in the fixtures")


def sync_again(clock):
    Repository.objects.filter(full_name=TRIO).update(etag="")
    clock.advance(200)
    sync.refresh([TRIO])


def test_one_that_leaves_the_list_is_closed_with_its_merge_unknown(spy, clock):
    sync.refresh([TRIO])
    assert not pr(9002).merge_unread
    close_on_github(spy.inner, 9002, merged=True)
    spy.reset()
    sync_again(clock)
    gone = pr(9002)
    assert (gone.state, gone.merged, gone.merge_unread) == ("closed", False, True)
    assert spy.count("get_pull") == 0  # the sync (which a page may wait on) asks nothing more
    # The API and the MCP tools say it is not known, rather than false
    assert PullSerializer(gone).data["merged"] is None
    assert PullSerializer(pr(9001)).data["merged"] is False


def test_housekeeping_reads_a_merged_one_as_merged(spy, clock):
    sync.refresh([TRIO])
    close_on_github(spy.inner, 9002, merged=True)
    sync_again(clock)
    spy.reset()
    detail = closed.settle(spy)
    assert spy.calls == [("get_pull", TRIO, 9002)]
    settled = pr(9002)
    assert (settled.state, settled.merged, settled.merge_unread) == ("closed", True, False)
    assert settled.shown_state == "merged"
    assert PullSerializer(settled).data["merged"] is True
    assert detail.startswith("1 merged, 0 closed without merging")
    assert detail.endswith("0 left for the next run")
    # Read once: the next run asks GitHub nothing
    spy.reset()
    closed.settle(spy)
    assert spy.calls == []


def test_housekeeping_reads_one_closed_without_merging_as_closed(spy, clock):
    sync.refresh([TRIO])
    close_on_github(spy.inner, 9002, merged=False)
    sync_again(clock)
    closed.settle(spy)
    settled = pr(9002)
    assert (settled.state, settled.merged, settled.merge_unread) == ("closed", False, False)
    assert settled.shown_state == "closed"
    assert PullSerializer(settled).data["merged"] is False


def test_one_github_will_not_show_keeps_its_state_and_is_not_asked_again(spy, clock):
    sync.refresh([TRIO])
    spy.inner.pulls = [p for p in spy.inner.pulls if not (p.repo == TRIO and p.number == 9002)]
    sync_again(clock)
    detail = closed.settle(spy)
    settled = pr(9002)
    assert (settled.state, settled.merged, settled.merge_unread) == ("closed", False, False)
    assert "1 not readable" in detail
    spy.reset()
    closed.settle(spy)
    assert spy.count("get_pull") == 0


class DownAfter:
    """A gateway whose get_pull answers `count` times, then cannot reach GitHub."""

    def __init__(self, inner, count):
        self.inner, self.count = inner, count

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def get_pull(self, full_name, number):
        if self.count == 0:
            raise GitHubUnavailable("GitHub is down")
        self.count -= 1
        return self.inner.get_pull(full_name, number)


def test_an_outage_keeps_what_was_read_and_leaves_the_rest_for_the_next_run(spy, clock):
    sync.refresh([TRIO])
    close_on_github(spy.inner, 9001, merged=True)
    close_on_github(spy.inner, 9002, merged=True)
    sync_again(clock)
    with pytest.raises(GitHubUnavailable, match="1 left"):
        closed.settle(DownAfter(spy.inner, 1))
    assert sorted(
        PullRequest.objects.filter(repository__full_name=TRIO, merge_unread=True).values_list(
            "number", flat=True
        )
    ) in ([9001], [9002])
    closed.settle(spy)
    assert pr(9001).merged and pr(9002).merged
    assert not PullRequest.objects.filter(merge_unread=True).exists()


def test_a_run_reads_at_most_its_limit_newest_update_first(spy, clock):
    sync.refresh([TRIO])
    close_on_github(spy.inner, 9001, merged=True)
    close_on_github(spy.inner, 9002, merged=True)
    sync_again(clock)
    newest = max((pr(9001), pr(9002)), key=lambda p: p.updated_at)
    spy.reset()
    detail = closed.settle(spy, limit=1)
    assert spy.calls == [("get_pull", TRIO, newest.number)]
    assert detail.endswith("1 left for the next run")


def test_one_listed_open_again_is_no_longer_unread(spy, clock):
    sync.refresh([TRIO])
    PullRequest.objects.filter(repository__full_name=TRIO, number=9003).update(
        state="closed", merge_unread=True
    )
    sync_again(clock)
    again = pr(9003)
    assert (again.state, again.merge_unread) == ("open", False)


def test_the_migration_marks_every_closed_one_saved_as_not_merged(spy):
    sync.refresh([TRIO])
    PullRequest.objects.filter(repository__full_name=TRIO, number=9001).update(state="closed")
    PullRequest.objects.filter(repository__full_name=TRIO, number=9002).update(
        state="closed", merged=True
    )
    migration = importlib.import_module("pulls.migrations.0012_pullrequest_merge_unread")
    migration.mark_unread(django_apps, None)
    unread = PullRequest.objects.filter(merge_unread=True).values_list("number", flat=True)
    assert list(unread) == [9001]  # not the merged one, nor the open one
