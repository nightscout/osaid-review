"""The saved pull requests: ETags, closing, outages, freshness."""

from datetime import UTC, datetime

import pytest
from django.core.management import call_command

from github import PullInfo, PullPage
from github.fixtures import simulate_outage
from github.gateway import RowFacts
from pulls import sync
from pulls.models import PullRequest, Repository
from tests.pulls_helpers import Spy, shipped_gateway

TRIO = "nightscout/Trio"


@pytest.fixture
def spy(db, use_gateway, clock):
    return use_gateway(Spy(shipped_gateway()))


def numbers(repo):
    return sorted(
        PullRequest.objects.filter(repository__full_name=repo, state="open").values_list(
            "number", flat=True
        )
    )


def test_the_first_read_saves_the_open_pull_requests(spy):
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9002, 9003]
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9002)
    assert pr.title == "Rework the treatment history filter sheet"
    assert (pr.author_login, pr.author_association) == (
        "sample-contributor",
        "FIRST_TIME_CONTRIBUTOR",
    )
    assert pr.first_time and pr.is_fork and not pr.draft
    assert pr.head_repo == "sample-contributor/Trio"
    assert (pr.head_ref, pr.base_ref, pr.labels) == ("history-filter-sheet", "dev", ["ui"])
    assert len(pr.head_sha) == 40 and pr.short_sha == pr.head_sha[:7]
    assert pr.updated_at.tzinfo is not None
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9001).is_fork is False
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9003).draft
    row = Repository.objects.get(full_name=TRIO)
    assert row.etag and row.fetched_at and row.last_error_at is None
    assert not PullRequest.objects.filter(number=8990).exists()  # closed ones are not in the list


def test_a_copy_younger_than_three_minutes_is_not_read_again(spy, clock):
    sync.refresh([TRIO])
    spy.reset()
    clock.advance(179)
    sync.refresh([TRIO])
    assert spy.count("list_open_pulls") == 0
    clock.advance(2)
    sync.refresh([TRIO])
    assert spy.count("list_open_pulls") == 1


def test_forcing_reads_whatever_the_age(spy):
    sync.refresh([TRIO])
    spy.reset()
    sync.refresh([TRIO], force=True)
    assert spy.count("list_open_pulls") == 1


def test_not_modified_keeps_everything_and_bumps_the_time(spy, clock):
    sync.refresh([TRIO])
    etag = Repository.objects.get(full_name=TRIO).etag
    before = Repository.objects.get(full_name=TRIO).fetched_at
    PullRequest.objects.filter(number=9001).update(title="Edited locally")
    spy.reset()
    clock.advance(200)
    sync.refresh([TRIO])
    # the saved ETag went along; the facts are younger than their own window: not read
    assert spy.calls == [("list_open_pulls", TRIO, etag)]
    assert PullRequest.objects.get(number=9001).title == "Edited locally"  # not touched
    assert Repository.objects.get(full_name=TRIO).fetched_at > before
    assert Repository.objects.get(full_name=TRIO).etag == etag


def test_a_changed_list_replaces_the_copy_and_closes_what_is_gone(spy, clock):
    sync.refresh([TRIO])
    gateway = spy.inner
    gateway.pulls = [p for p in gateway.pulls if p.number != 9002]
    changed = next(p for p in gateway.pulls if p.number == 9001)
    gateway.pulls[gateway.pulls.index(changed)] = PullInfo(
        **{**changed.__dict__, "title": "A new title", "head_sha": "f" * 40}
    )
    clock.advance(200)
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9003]
    assert PullRequest.objects.get(number=9001).title == "A new title"
    # kept: runs refer to it
    gone = PullRequest.objects.get(repository__full_name=TRIO, number=9002)
    assert gone.state == "closed" and not gone.is_open
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9002).title.startswith(
        "Rework"
    )


class CutOff:
    """A gateway whose list stops short: it says so, and leaves out one pull request."""

    def __init__(self, inner, leave_out, complete):
        self.inner, self.leave_out, self.complete = inner, leave_out, complete

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def list_open_pulls(self, full_name, etag):
        page = self.inner.list_open_pulls(full_name, None)
        kept = [p for p in page.pulls if p.number != self.leave_out]
        return PullPage(kept, page.etag, self.complete)


def test_an_incomplete_list_closes_nothing(spy, clock, use_gateway):
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9002, 9003]
    use_gateway(CutOff(spy.inner, leave_out=9002, complete=False))
    clock.advance(200)
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9002, 9003]  # 9002 may be on a page that was not read
    assert Repository.objects.get(full_name=TRIO).last_error_at is None


def test_a_complete_list_still_closes_what_is_missing(spy, clock, use_gateway):
    sync.refresh([TRIO])
    use_gateway(CutOff(spy.inner, leave_out=9002, complete=True))
    clock.advance(200)
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9003]


def test_an_incomplete_list_still_saves_the_pull_requests_it_has(spy, clock, use_gateway):
    use_gateway(CutOff(spy.inner, leave_out=9002, complete=False))
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9003]


def test_an_outage_keeps_the_saved_data_and_says_so(spy, clock):
    sync.refresh([TRIO])
    fetched = Repository.objects.get(full_name=TRIO).fetched_at
    clock.advance(500)
    simulate_outage(True)
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9002, 9003]
    row = Repository.objects.get(full_name=TRIO)
    assert row.fetched_at == fetched and row.last_error_at is not None
    state = sync.status([TRIO])
    assert state.failed and state.failed_as_of == fetched
    # it is tried again at once, and the failure clears when it works
    simulate_outage(False)
    sync.refresh([TRIO])
    assert Repository.objects.get(full_name=TRIO).last_error_at is None
    assert not sync.status([TRIO]).failed


def test_a_first_read_that_fails_leaves_a_record_and_no_pull_requests(spy):
    simulate_outage(True)
    sync.refresh([TRIO])
    assert PullRequest.objects.count() == 0
    state = sync.status([TRIO])
    assert state.failed and state.failed_as_of is None and state.as_of is None


def test_only_the_repositories_asked_for_are_read(spy):
    sync.refresh([TRIO, "nightscout/nocturne", "nightscout/trio"])  # a repeat in other case
    assert sorted(c[1] for c in spy.calls if c[0] == "list_open_pulls") == [
        TRIO,
        "nightscout/nocturne",
    ]
    assert not Repository.objects.filter(full_name="LoopKit/Loop").exists()


def test_many_repositories_are_read_together(spy):
    repos = [r.info.full_name for r in spy.inner._repos.values()][:30]
    sync.refresh(repos)
    assert spy.count("list_open_pulls") == len(repos)
    assert Repository.objects.exclude(fetched_at=None, last_error_at=None).count() == len(repos)


def test_pulls_are_stored_once_per_repository(spy):
    sync.refresh([TRIO])
    sync.refresh([TRIO], force=True)
    assert PullRequest.objects.filter(repository__full_name=TRIO).count() == 3
    assert (
        sync.store_pull(spy.inner.get_pull(TRIO, 9001)).pk
        == PullRequest.objects.get(repository__full_name=TRIO, number=9001).pk
    )


def test_a_pull_request_whose_head_repository_is_gone_counts_as_from_a_fork(spy):
    info = spy.inner.get_pull(TRIO, 9001)
    stored = sync.store_pull(PullInfo(**{**info.__dict__, "head_repo": None}))
    assert stored.head_repo == "" and stored.is_fork
    same = sync.store_pull(PullInfo(**{**info.__dict__, "head_repo": "NIGHTSCOUT/trio"}))
    assert not same.is_fork


def test_the_sync_command_reads_now_and_seed_demo_is_safe_to_run_twice(spy, capsys):
    call_command("sync_prs", "nocturne")
    assert numbers("nightscout/nocturne") == [9020]
    assert not PullRequest.objects.filter(repository__full_name=TRIO).exists()
    call_command("seed_demo")
    call_command("seed_demo")
    out = capsys.readouterr().out
    assert out.count("open pull requests") == 3
    assert numbers(TRIO) == [9001, 9002, 9003]
    assert numbers("jwoglom/TandemKit") == [9004]
    assert PullRequest.objects.count() == 7
    # the fork's pull requests are reached through "Your repositories": not synced here
    assert not PullRequest.objects.filter(repository__full_name="example-dev/Trio").exists()
    with pytest.raises(Exception, match="No such project"):
        call_command("sync_prs", "nothing")


def test_times_are_aware(spy):
    sync.refresh(["nightscout/nocturne"])
    pr = PullRequest.objects.get()
    assert pr.updated_at < datetime.now(UTC) and pr.seen_at.tzinfo is not None


# ---------------------------------------------------------------- the facts beside each row


def test_the_facts_are_saved_with_the_pull_request(spy):
    spy.inner.facts[(TRIO, 9002)] = RowFacts(
        9002,
        spy.inner.get_pull(TRIO, 9002).head_sha,
        "failure",
        2,
        1,
        5,
        "changes_requested",
        7,
        120,
        31,
    )
    sync.refresh([TRIO])
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9002)
    assert (pr.checks_state, pr.checks_failed, pr.checks_running, pr.checks_passed) == (
        "failure",
        2,
        1,
        5,
    )
    assert (pr.review_decision, pr.comment_count, pr.additions, pr.deletions) == (
        "changes_requested",
        7,
        120,
        31,
    )
    assert pr.facts_sha == pr.head_sha and pr.facts_at is not None and pr.facts_current
    other = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert (other.checks_state, other.review_decision) == ("success", "approved")


def checks_pending(spy, number=9001):
    """GitHub now says one pull request's checks are running (as when a run starts or ends:
    nothing in the list changes)."""
    head = spy.inner.get_pull(TRIO, number).head_sha
    spy.inner.facts[(TRIO, number)] = RowFacts(number, head, "pending", 0, 2, 4, "", 0, 1, 1)


def edit(spy, which, **changes):
    """GitHub now describes one pull request differently."""
    gateway = spy.inner
    pull = gateway.get_pull(TRIO, which)
    gateway.pulls[gateway.pulls.index(pull)] = PullInfo(**{**pull.__dict__, **changes})


def facts_calls(spy):
    return [call for call in spy.calls if call[0] == "row_facts"]


def test_the_facts_query_asks_for_as_many_as_are_open(spy):
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]


def test_a_repository_with_nothing_open_is_never_asked_for_facts(spy, clock):
    workspace = "LoopKit/LoopWorkspace"
    sync.refresh([workspace])
    sync.refresh([workspace], force=True)
    clock.advance(10_000)
    sync.refresh([workspace])
    assert spy.count("list_open_pulls") == 3 and spy.count("row_facts") == 0
    assert Repository.objects.get(full_name=workspace).last_error_at is None


def test_an_unchanged_list_reads_no_facts_until_they_are_older_than_their_window(
    spy, clock, settings
):
    assert settings.PULLS_FACTS_SECONDS == 600
    sync.refresh([TRIO])
    checks_pending(spy)
    spy.reset()
    for _ in range(3):  # three list refreshes, each a "not modified", within ten minutes
        clock.advance(181)
        sync.refresh([TRIO])
    assert spy.count("list_open_pulls") == 3 and spy.count("row_facts") == 0
    assert (
        PullRequest.objects.get(repository__full_name=TRIO, number=9001).checks_state == "success"
    )
    clock.advance(181)  # 724 s since the facts were read
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert (pr.checks_state, pr.checks_running, pr.review_decision) == ("pending", 2, "")


def test_the_facts_window_is_a_setting(spy, clock, settings):
    settings.PULLS_FACTS_SECONDS = 180
    sync.refresh([TRIO])
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert spy.count("row_facts") == 1


def test_a_new_pull_request_in_the_list_reads_the_facts_with_it(spy, clock):
    sync.refresh([TRIO])
    opened = spy.inner.get_pull(TRIO, 9001)
    spy.inner.pulls.append(PullInfo(**{**opened.__dict__, "number": 9005, "head_sha": "d" * 40}))
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 4)]
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9005).facts_current


def test_an_updated_pull_request_reads_the_facts_with_the_list(spy, clock):
    """A review or a comment moves the pull request's updated_at (and the list's ETag)."""
    sync.refresh([TRIO])
    checks_pending(spy)
    edit(spy, 9002, title="Retitled", updated_at=clock.current)
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]
    assert (
        PullRequest.objects.get(repository__full_name=TRIO, number=9001).checks_state == "pending"
    )


def test_a_list_that_answers_anew_with_the_same_pull_requests_reads_no_facts(spy, clock):
    """The list's ETag also moves for what the lists do not show (each entry carries its
    repository, whose push time and counts change all day): only numbers, heads and updates
    count as a change."""
    sync.refresh([TRIO])
    edit(spy, 9002, title="Retitled, and nothing else moved")
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert spy.count("list_open_pulls") == 1 and spy.count("row_facts") == 0
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9002).title.startswith(
        "Retitled"
    )


def test_a_pull_request_at_a_new_head_gets_its_facts_at_once(spy, clock):
    sync.refresh([TRIO])
    edit(spy, 9001, head_sha="e" * 40)
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert pr.head_sha == pr.facts_sha == "e" * 40 and pr.facts_current


def test_what_the_pull_request_page_saved_first_still_brings_fresh_facts(spy, clock):
    """The pull request page saves a new head, or a newer update, that it reads before the list
    does. The list then has nothing new to say, but the facts no longer apply."""
    sync.refresh([TRIO])
    edit(spy, 9001, head_sha="e" * 40)
    sync.store_pull(spy.inner.get_pull(TRIO, 9001))  # as the pull request page does
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9001).facts_current

    etag = Repository.objects.get(full_name=TRIO).etag
    checks_pending(spy, 9002)
    clock.advance(30)
    edit(spy, 9002, updated_at=clock.current)  # a new comment
    sync.store_pull(spy.inner.get_pull(TRIO, 9002))
    spy.reset()
    clock.advance(151)
    sync.refresh([TRIO])
    assert spy.calls == [("list_open_pulls", TRIO, etag), ("row_facts", TRIO, 3)]
    assert (
        PullRequest.objects.get(repository__full_name=TRIO, number=9002).checks_state == "pending"
    )
    spy.reset()
    clock.advance(181)
    sync.refresh([TRIO])
    assert spy.count("row_facts") == 0  # read since that update: not again


def test_forcing_reads_the_facts_whatever_their_age(spy):
    sync.refresh([TRIO])
    checks_pending(spy)
    spy.reset()
    sync.refresh([TRIO], force=True)
    assert facts_calls(spy) == [("row_facts", TRIO, 3)]
    assert (
        PullRequest.objects.get(repository__full_name=TRIO, number=9001).checks_state == "pending"
    )


def test_failing_to_read_facts_keeps_the_old_ones_and_is_no_failure_of_the_repository(spy, clock):
    sync.refresh([TRIO])
    before = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    spy.inner.facts_down = True
    clock.advance(601)
    sync.refresh([TRIO])
    assert spy.count("row_facts") == 2  # asked for, and failed
    row = Repository.objects.get(full_name=TRIO)
    assert row.last_error_at is None
    assert sync.status([TRIO]).failed is False
    after = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert after.facts_at == before.facts_at and after.checks_state == "success"
    assert row.fetched_at > before.facts_at  # the list itself was read


def test_facts_about_an_older_head_are_not_current(spy, clock):
    sync.refresh([TRIO])
    gateway = spy.inner
    changed = gateway.get_pull(TRIO, 9001)
    gateway.pulls[gateway.pulls.index(changed)] = PullInfo(
        **{**changed.__dict__, "head_sha": "e" * 40}
    )
    gateway.facts_down = True  # the new head's facts cannot be read yet
    clock.advance(200)
    sync.refresh([TRIO])
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert pr.head_sha == "e" * 40 and pr.facts_sha == changed.head_sha
    assert pr.checks_state == "success" and not pr.facts_current
    gateway.facts_down = False
    clock.advance(200)
    sync.refresh([TRIO])
    assert PullRequest.objects.get(repository__full_name=TRIO, number=9001).facts_current


# ---------------------------------------------------------------- what a read costs the database


def _writes(queries):
    """The queries that wrote pull requests, but for the one that closes what a list left out."""
    return [
        q["sql"]
        for q in queries
        if q["sql"].startswith(('UPDATE "pulls_pullrequest"', 'INSERT INTO "pulls_pullrequest"'))
        and 'SET "state"' not in q["sql"]
    ]


def test_a_list_that_answers_anew_writes_only_the_pull_requests_that_changed(spy, clock):
    """Another worker's token gets the whole list for an ETag (GitHub's "not modified" is per
    token): what is as it was saved is marked seen in one query, not written one by one."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    sync.refresh([TRIO])
    before = {
        pr.number: pr.seen_at for pr in PullRequest.objects.filter(repository__full_name=TRIO)
    }
    Repository.objects.filter(full_name=TRIO).update(etag="")  # as with another token
    clock.advance(181)
    with CaptureQueriesContext(connection) as queries:
        sync.refresh([TRIO])
    assert spy.count("list_open_pulls") == 2
    written = _writes(queries)
    assert len(written) == 1 and 'SET "seen_at"' in written[0]  # and nothing else
    after = {pr.number: pr.seen_at for pr in PullRequest.objects.filter(repository__full_name=TRIO)}
    assert all(after[number] > before[number] for number in (9001, 9002, 9003))

    edit(spy, 9002, title="Retitled")
    Repository.objects.filter(full_name=TRIO).update(etag="")
    clock.advance(181)
    with CaptureQueriesContext(connection) as queries:
        sync.refresh([TRIO])
    written = _writes(queries)
    assert len(written) == 2  # the retitled one, and the others seen
    assert sum('"title" = ' in sql for sql in written) == 1
    retitled = PullRequest.objects.get(repository__full_name=TRIO, number=9002)
    assert retitled.title == "Retitled" and retitled.seen_at > after[9002]


def test_a_closed_pull_request_listed_again_is_open_again(spy, clock):
    sync.refresh([TRIO])
    PullRequest.objects.filter(repository__full_name=TRIO, number=9003).update(state="closed")
    Repository.objects.filter(full_name=TRIO).update(etag="")
    clock.advance(181)
    sync.refresh([TRIO])
    assert numbers(TRIO) == [9001, 9002, 9003]


class Watching:
    """A gateway that notes, in the thread that reads, whether a snapshot of where the Apps are
    installed is held and how many queries the thread has made."""

    def __init__(self, inner):
        self.inner = inner
        self.seen = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def list_open_pulls(self, full_name, etag):
        from django.db import connection

        from housekeeping import state

        self.seen.append((state._held.get() is not None, len(connection.queries)))
        return self.inner.list_open_pulls(full_name, etag)


def test_the_reads_choose_their_tokens_from_a_snapshot_not_the_database(spy, use_gateway):
    watching = use_gateway(Watching(spy))
    sync.refresh([TRIO, "nightscout/cgm-remote-monitor"])
    assert len(watching.seen) == 2
    assert all(held for held, _ in watching.seen)
