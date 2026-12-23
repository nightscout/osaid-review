"""A pull request's page is drawn from the reads saved in the database, and old ones are checked
against GitHub after the page is sent (pulls.prdata, pulls.pagerefresh)."""

import json
import logging
from dataclasses import replace
from datetime import timedelta

import pytest

from github import GitHubUnavailable
from github.fixtures import FixtureGateway, Identity
from pulls import pagerefresh, sync
from pulls.models import KeptRead, PullRequest
from pulls.prdata import CHANGING, DETAIL, PullData, same_read
from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES
from tests.pulls_helpers import Spy, body, hand_gateway
from tests.runs_helpers import DEPLOYED
from tests.test_timing import timing_lines

REPO, NUMBER = "jwoglom/TandemKit", 9004
PAGE = f"/pr/{REPO}/{NUMBER}/"


@pytest.fixture
def keeping(settings):
    settings.LOCAL_MODE = None  # the real behaviour: reads are saved
    return settings


@pytest.fixture
def after_page(keeping):
    """Old reads are checked after the page, by checks the test runs itself."""
    keeping.PULLS_PAGE_REFRESH = "deferred"
    pagerefresh._deferred.clear()
    yield keeping
    pagerefresh._deferred.clear()


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(hand_gateway()))


@pytest.fixture
def pr(spy, db) -> PullRequest:
    return sync.store_pull(spy.inner.get_pull(REPO, NUMBER), asked=REPO)


def page_reads(data: PullData) -> list:
    """What the Overview reads, in its order."""
    return [data.detail(), data.head_checks(), data.commits(), data.timeline(), data.threads()]


def test_a_page_saves_its_reads_and_the_next_one_asks_github_nothing(spy, pr, keeping, clock):
    first = page_reads(PullData(pr, spy))
    assert all(value is not None for value in first)
    assert set(KeptRead.objects.values_list("name", flat=True)) == {
        "detail",
        "checks",
        "commits",
        "timeline",
        "threads",
    }
    spy.reset()
    clock.advance(10)
    data = PullData(pr, spy)
    assert page_reads(data) == first
    assert spy.calls == []
    assert data.page_sync.synced_at == clock.current - timedelta(seconds=10)
    assert data.page_sync.checking is False


def test_inline_an_old_read_is_read_again_while_the_page_is_drawn(spy, pr, keeping, clock):
    page_reads(PullData(pr, spy))
    spy.reset()
    clock.advance(CHANGING + 1)
    data = PullData(pr, spy)
    page_reads(data)
    assert spy.count("pull_timeline") == 1 and spy.count("commit_checks") == 1
    assert spy.count("pull_commits") == 0  # kept per head commit, for longer
    assert data.page_sync.checking is False and pagerefresh._deferred == []


def test_an_old_read_is_shown_at_once_and_checked_after_the_page(spy, pr, after_page, clock):
    first = page_reads(PullData(pr, spy))
    spy.reset()
    clock.advance(DETAIL + 1)
    data = PullData(pr, spy)
    assert page_reads(data) == first
    assert spy.calls == []  # nothing waited for GitHub
    sync_line = data.page_sync
    assert sync_line.checking and sync_line.synced_at == clock.current - timedelta(
        seconds=DETAIL + 1
    )
    assert pagerefresh.state(pr, sync_line.since).checking
    clock.advance(1)
    assert pagerefresh.run_deferred() == 1
    asked = {call[0] for call in spy.calls}
    assert {"get_pull_detail", "pull_timeline", "review_threads", "commit_checks"} <= asked
    assert "pull_commits" not in asked  # not old yet: not shown old, not read again
    after = pagerefresh.state(pr, sync_line.since)
    assert not after.checking and not after.changed and not after.failed
    assert after.synced_at == clock.current
    # the next page shows what the check read, and checks nothing
    spy.reset()
    again = PullData(pr, spy)
    page_reads(again)
    assert spy.calls == [] and not again.page_sync.checking


def test_a_check_that_finds_something_new_says_so_to_the_page(
    spy, pr, after_page, clock, monkeypatch
):
    page_reads(PullData(pr, spy))
    clock.advance(CHANGING + 1)
    data = PullData(pr, spy)
    page_reads(data)
    assert data.page_sync.checking
    timeline = spy.inner.pull_timeline(REPO, NUMBER)
    assert timeline.events
    monkeypatch.setattr(
        spy.inner, "pull_timeline", lambda repo, number: replace(timeline, events=())
    )
    clock.advance(1)
    pagerefresh.run_deferred()
    found = pagerefresh.state(pr, data.page_sync.since)
    assert found.changed and not found.checking
    assert PullData(pr, spy).timeline().events == ()
    # a page drawn after the change is not told to draw itself again
    assert not pagerefresh.state(pr, clock.current).changed


def test_a_check_follows_a_push_to_the_new_head(spy, pr, after_page, clock, monkeypatch):
    page_reads(PullData(pr, spy))
    clock.advance(DETAIL + 1)
    data = PullData(pr, spy)
    page_reads(data)
    assert data.page_sync.checking
    old_head = pr.head_sha
    detail = spy.inner.get_pull_detail(REPO, NUMBER)
    new_head = "f" * 40
    moved = replace(detail, info=replace(detail.info, head_sha=new_head))
    monkeypatch.setattr(spy.inner, "get_pull_detail", lambda repo, number: moved)
    spy.reset()
    clock.advance(1)
    pagerefresh.run_deferred()
    pr.refresh_from_db()
    assert pr.head_sha == new_head
    assert ("commit_checks", REPO, new_head) in spy.calls
    assert pagerefresh.state(pr, data.page_sync.since).changed
    assert old_head != new_head


def test_a_saved_read_is_never_taken_as_news_about_the_pull_request(spy, pr, after_page, clock):
    """The lists' sync saw a push the saved read has not: the page does not move the pull
    request back to the head the saved read names, and checks GitHub."""
    page_reads(PullData(pr, spy))
    PullRequest.objects.filter(pk=pr.pk).update(head_sha="e" * 40)
    pr.refresh_from_db()
    clock.advance(5)  # the saved read is not old
    data = PullData(pr, spy)
    data.detail()
    pr.refresh_from_db()
    assert pr.head_sha == "e" * 40
    assert data.page_sync.checking


def test_a_check_that_cannot_reach_github_keeps_what_was_saved(
    spy, pr, after_page, clock, monkeypatch
):
    first = page_reads(PullData(pr, spy))
    clock.advance(DETAIL + 1)
    data = PullData(pr, spy)
    page_reads(data)
    assert data.page_sync.checking

    def down(*args):
        raise GitHubUnavailable("GitHub is down")

    for name in ("get_pull_detail", "pull_timeline", "review_threads", "commit_checks"):
        monkeypatch.setattr(spy.inner, name, down)
    pagerefresh.run_deferred()
    found = pagerefresh.state(pr, data.page_sync.since)
    assert found.failed and not found.changed and not found.checking
    assert page_reads(PullData(pr, spy)) == first


def test_a_page_with_old_reads_says_it_is_checking_and_the_page_can_ask(
    client, django_user_model, use_gateway, use_registry, after_page, clock
):
    gw = use_gateway(
        FixtureGateway.from_path(
            SHIPPED_FIXTURES,
            {"someone": Identity(teams={"nightscout/trio-codeowners"})},
            pulls_path=SHIPPED_PULL_FIXTURES,
        )
    )
    use_registry(DEPLOYED)
    client.force_login(django_user_model.objects.create(username="someone"))
    first = body(client.get(PAGE))
    assert "Synced from GitHub just now" in first
    assert "Checking GitHub for changes" not in first
    assert gw is not None
    clock.advance(10 * 60)
    page = body(client.get(PAGE))
    assert "Synced from GitHub 10 minutes ago" in page
    assert "Checking GitHub for changes" in page
    since = page.split(f"/pr/{REPO}/{NUMBER}/sync/?since=", 1)[1].split('"', 1)[0]
    asked = json.loads(client.get(f"{PAGE}sync/?since={since}").content)
    assert asked["checking"] is True and asked["changed"] is False
    clock.advance(1)
    assert pagerefresh.run_deferred() == 1
    asked = json.loads(client.get(f"{PAGE}sync/?since={since}").content)
    assert asked == {
        "checking": False,
        "changed": False,
        "failed": False,
        "synced_seconds_ago": 0,
    }


def test_a_hidden_pull_request_has_no_sync_state(
    client, django_user_model, use_registry, after_page, use_gateway
):
    use_gateway(
        FixtureGateway.from_path(
            SHIPPED_FIXTURES,
            {"someone": Identity(teams={"nightscout/trio-codeowners"})},
            pulls_path=SHIPPED_PULL_FIXTURES,
        )
    )
    use_registry(DEPLOYED)
    client.force_login(django_user_model.objects.create(username="someone"))
    assert client.get("/pr/nightscout/nowhere/1/sync/").status_code == 404


def test_reads_that_differ_only_in_image_tokens_are_the_same_while_the_images_load(clock):
    old = '<img src="https://private-user-images.githubusercontent.com/1.png?jwt=aaa.bbb.ccc">'
    new = old.replace("aaa.bbb.ccc", "ddd.eee.fff")
    now = clock.current
    assert same_read(old, new, now - timedelta(seconds=60), now)
    assert not same_read(old, new, now - timedelta(minutes=10), now)  # the old images stopped
    assert not same_read(old, old.replace("1.png", "2.png"), now, now)


def test_housekeeping_deletes_reads_not_made_for_two_weeks(spy, pr, keeping, clock):
    page_reads(PullData(pr, spy))
    count = KeptRead.objects.count()
    clock.advance(pagerefresh.KEPT_READ_DAYS * 86400 - 60)
    assert pagerefresh.prune() == 0
    clock.advance(120)
    assert pagerefresh.prune() == count
    assert not KeptRead.objects.exists()


def test_synced_words():
    from datetime import UTC, datetime

    at = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    words = pagerefresh.synced_words
    assert words(at, at + timedelta(seconds=59)) == "just now"
    assert words(at, at + timedelta(minutes=1)) == "1 minute ago"
    assert words(at, at + timedelta(minutes=12)) == "12 minutes ago"
    assert words(at, at + timedelta(hours=3)) == "3 hours ago"
    assert words(at, at + timedelta(days=2)) == "2 days ago"
    assert words(None) == ""


@pytest.mark.django_db(transaction=True)
def test_a_check_runs_in_a_thread_of_the_worker(spy, keeping, clock, caplog):
    keeping.PULLS_PAGE_REFRESH = "background"
    pr = sync.store_pull(spy.inner.get_pull(REPO, NUMBER), asked=REPO)
    page_reads(PullData(pr, spy))
    clock.advance(DETAIL + 1)
    data = PullData(pr, spy)
    page_reads(data)
    keys = list(data._old)
    asked = clock.current
    PullRequest.objects.filter(pk=pr.pk).update(page_check_at=asked)
    clock.advance(1)
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        pagerefresh._executor().submit(pagerefresh._run, pr.pk, keys, asked).result(timeout=30)
    # a check that went well is logged too, with what it cost
    [line] = timing_lines(caplog)
    assert (line["work"], line["pull"], line["reads"]) == ("page_check", str(pr.pk), str(len(keys)))
    assert line["outcome"] in ("changed", "unchanged") and int(line["db_queries"]) > 0
    found = pagerefresh.state(pr, data.started)
    assert not found.checking and not found.failed
    assert found.synced_at == clock.current
