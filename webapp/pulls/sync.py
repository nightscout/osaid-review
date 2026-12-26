"""The saved copy of each repository's open pull requests, and keeping it fresh.

A repository is read again once its copy is older than settings.PULLS_FRESH_SECONDS (or when
asked to), with the saved ETag so an unchanged list costs almost nothing. GitHub answers "not
modified" only to the token the ETag was given to, so a list read with another token (another
worker's, or this one's next) comes back whole: a pull request in it that is as it was saved is
not written again, only marked seen with the others in one query. Reads run in a small thread
pool and touch no database (where the Apps are installed, which chooses the token, is read once
before them: housekeeping.state.snapshot); every write happens on the calling thread. A pull
request that is no longer in a complete open list is marked closed, never deleted: runs refer to
it. The list cannot say whether it was merged, so it is marked `merge_unread` until housekeeping
reads it from GitHub (pulls.closed). If GitHub cannot be reached the saved copy stays and the
failure is recorded, for the page to say so.

The facts the lists show beside each pull request (checks, review, size, comments) are one
GraphQL query per repository, and GraphQL has no "not modified": every query costs points. So
they are read with the list only when they may have changed: the list changed (a pull request
is new, gone, updated or at another head commit), a saved fact is missing, about an older head
commit or older than the pull request's last update, or the repository's facts are older than
settings.PULLS_FACTS_SECONDS (checks finish without the list changing, so this bounds how stale
they get). A forced refresh reads them whatever their age. A repository with nothing open is
never asked, and the query asks for as many pull requests as are open. Failing to read facts is
not a failure of the repository: the old facts stay, and the head commit they were read at says
whether they still apply.

The lists' Refresh button forces a repository at most once per
settings.PULLS_REFRESH_COOLDOWN_SECONDS, whoever presses it: the time is saved on the Repository
row, so every worker and every person shares it.

Repositories are asked for by name (the config's, `.gitmodules`', a link's), but read and saved
by row: a name a repository had before a rename finds the row, the list is read under the name
the row has now (so a renamed repository is not redirected every time), and what GitHub answers
(its name and id beside each pull request, and with the facts) is recorded by
`repositories.learn`.
"""

import os
import threading
from collections.abc import Iterable, Set
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import connections, transaction

from github import GitHubError, PullInfo, PullPage, get_gateway
from github.gateway import Gateway, RowFactsPage
from housekeeping import state as housekeeping_state
from osaid_review import timing

from . import clock, repositories
from .models import PullRequest, Repository

# The repositories' reads, a few at a time, by one pool of threads per process kept for its life:
# the threads (and the database connections they borrow) are reused, not made per request.
# GitHub sees at most github.client.MAX_IN_FLIGHT requests at once from the process anyway.
MAX_WORKERS = 5
_pool: ThreadPoolExecutor | None = None
_pool_pid: int | None = None
_pool_lock = threading.Lock()


def _executor() -> ThreadPoolExecutor:
    """This process's pool (made again after a fork: threads do not survive one)."""
    global _pool, _pool_pid
    with _pool_lock:
        if _pool is None or _pool_pid != os.getpid():
            _pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="github-read")
            _pool_pid = os.getpid()
        return _pool


@dataclass(frozen=True)
class _Read:
    """What one repository's reads came back with. `page` is None when the open list could not be
    read, and `facts` when they could not be or did not need to be; `error` says why not."""

    page: PullPage | None = None
    error: GitHubError | None = None
    facts: RowFactsPage | None = None


@dataclass(frozen=True)
class _Saved:
    """A repository's saved open pull requests, as the reads see them (they touch no database):
    each one's head commit and last update by number, and whether their facts are due anyway."""

    pulls: dict[int, tuple[str, datetime]]
    facts_due: bool


def _unique(repos: Iterable[str]) -> list[str]:
    seen: dict[str, str] = {}
    for repo in repos:
        seen.setdefault(repo.lower(), repo)
    return list(seen.values())


def is_stale_at(moment: datetime | None) -> bool:
    """Whether something read at `moment` is older than a copy is trusted for."""
    if moment is None:
        return True
    return clock.now() - moment >= timedelta(seconds=settings.PULLS_FRESH_SECONDS)


def is_stale(row: Repository | None) -> bool:
    return row is None or is_stale_at(row.fetched_at)


def _values(info: PullInfo) -> dict:
    """What is saved of a pull request as GitHub described it (all but when it was seen)."""
    head = info.head_repo or ""
    values = {
        "title": info.title,
        "body": info.body,
        "author_login": info.author_login,
        "author_association": info.author_association,
        "draft": info.draft,
        "head_ref": info.head_ref,
        "head_sha": info.head_sha,
        "head_repo": head,
        "is_fork": head.lower() != info.repo.lower(),
        "base_ref": info.base_ref,
        "labels": list(info.labels),
        "requested_reviewers": list(info.requested_reviewers),
        "assignees": list(info.assignees),
        "updated_at": info.updated_at,
        "html_url": info.html_url,
        "state": info.state,
        "merged": info.merged,
        "merge_unread": False,  # GitHub said, here, whether it was merged
    }
    if info.created_at is not None:  # a source that does not say leaves what is saved
        values["created_at"] = info.created_at
    return values


def _write(
    repository: Repository, number: int, values: dict, existing: PullRequest | None
) -> PullRequest:
    if existing is None:
        return PullRequest.objects.create(
            repository=repository, number=number, seen_at=clock.now(), **values
        )
    existing.repository = repository
    existing.seen_at = clock.now()
    for field, value in values.items():
        setattr(existing, field, value)
    existing.save()
    return existing


def store_pull(
    info: PullInfo, *, asked: str = "", repository: Repository | None = None
) -> PullRequest:
    """Save one pull request as GitHub described it (a new one or an update), in `repository`,
    else in the repository GitHub named with it (which was asked for as `asked`: see
    `repositories.learn`)."""
    if repository is None:
        repository = repositories.learn(info.repo, info.repo_id, asked=asked or info.repo)
    existing = PullRequest.objects.filter(repository=repository, number=info.number).first()
    return _write(repository, info.number, _values(info), existing)


def _store_list(row: Repository, pulls: list[PullInfo]) -> None:
    """Save a repository's listed pull requests. The saved ones are read in one query; one that
    is as GitHub describes it is not written, only marked seen now, all of those in one query."""
    saved = {
        pr.number: pr
        for pr in PullRequest.objects.filter(
            repository=row, number__in=[info.number for info in pulls]
        )
    }
    unchanged: list[int] = []
    for info in pulls:
        values = _values(info)
        existing = saved.get(info.number)
        if existing is not None and all(
            getattr(existing, field) == value for field, value in values.items()
        ):
            unchanged.append(existing.pk)
        else:
            _write(row, info.number, values, existing)
    if unchanged:
        PullRequest.objects.filter(pk__in=unchanged).update(seen_at=clock.now())


@timing.timed("pulls_save")
def _apply(row: Repository, page: PullPage) -> Repository:
    """Save the list GitHub gave for `row`, and when it was read. Returns the row it belongs
    to: `row`, renamed if GitHub named it otherwise, or the row `row` turned out to be."""
    now = clock.now()
    with transaction.atomic():
        if page.pulls:
            first = page.pulls[0]  # every pull request of a list names the same repository
            row = repositories.learn(first.repo, first.repo_id, asked=row.full_name)
        if page.pulls is not None:
            _store_list(row, page.pulls)
            if page.complete:
                # Only a whole list can say a pull request is gone; a cut-off one cannot
                listed = {info.number for info in page.pulls}
                gone = PullRequest.objects.filter(repository=row, state="open").exclude(
                    number__in=listed
                )
                # The list does not say whether they were merged: housekeeping reads each
                # (pulls.closed), not this read, which a page view may be waiting on
                gone.update(state="closed", merge_unread=True)
        row.etag = page.etag or ""
        row.fetched_at = now
        row.last_error_at = None
        Repository.objects.filter(pk=row.pk).update(
            etag=row.etag, fetched_at=now, last_error_at=None
        )
    return row


@timing.timed("pulls_save")
def _save_facts(row: Repository, page: RowFactsPage) -> None:
    """Keep what GitHub said about each open pull request it knows. A pull request it did not
    mention keeps its old facts."""
    now = clock.now()
    with transaction.atomic():
        if page.full_name:
            row = repositories.learn(page.full_name, page.repo_id, asked=row.full_name)
        for number, facts in page.facts.items():
            PullRequest.objects.filter(repository=row, number=number, state="open").update(
                checks_state=facts.checks,
                checks_failed=facts.failed,
                checks_running=facts.running,
                checks_passed=facts.passed,
                review_decision=facts.review,
                comment_count=facts.comments,
                people=[[person.login, person.stance] for person in facts.people],
                additions=facts.additions,
                deletions=facts.deletions,
                facts_sha=facts.head_sha,
                facts_at=now,
            )


def _saved(ids: Iterable[int]) -> dict[int, _Saved]:
    """What is saved of each repository's open pull requests (by row id), in one query."""
    ids = list(ids)
    pulls: dict[int, dict[int, tuple[str, datetime]]] = {pk: {} for pk in ids}
    due = dict.fromkeys(ids, False)
    oldest = clock.now() - timedelta(seconds=settings.PULLS_FACTS_SECONDS)
    rows = PullRequest.objects.filter(repository_id__in=ids, state="open").values_list(
        "repository_id", "number", "head_sha", "updated_at", "facts_sha", "facts_at"
    )
    for pk, number, head, updated, facts_sha, facts_at in rows:
        pulls[pk][number] = (head, updated)
        if facts_at is None or facts_sha != head or updated > facts_at or facts_at <= oldest:
            due[pk] = True
    return {pk: _Saved(pulls[pk], due[pk]) for pk in ids}


def _facts_count(page: PullPage, saved: _Saved, force: bool) -> int:
    """How many pull requests' facts to read with this list: the open count, or 0 for none.
    Never when nothing is open; otherwise only when forced, when the list differs from the saved
    copy, or when the saved facts are due."""
    if page.pulls is None:  # not modified: the saved copy is the list
        count, changed = len(saved.pulls), False
    else:
        listed = {info.number: (info.head_sha, info.updated_at) for info in page.pulls}
        count = len(listed)
        if page.complete:
            changed = listed != saved.pulls
        else:  # a cut-off list cannot say what is gone
            changed = any(saved.pulls.get(number) != seen for number, seen in listed.items())
    if count and (force or changed or saved.facts_due):
        return count
    return 0


def _record_failure(row: Repository) -> None:
    row.last_error_at = clock.now()
    Repository.objects.filter(pk=row.pk).update(last_error_at=row.last_error_at)


def refresh(repos: Iterable[str], *, force: bool = False, gateway: Gateway | None = None) -> None:
    """Read the open pull requests of each repository whose copy is stale (all of them, and
    their facts whatever their age, when `force`), in parallel, and save them. Never raises for
    a GitHub failure."""
    rows = _rows(_unique(repos))
    _read(rows, set(rows) if force else set(), gateway)


def press_refresh(repos: Iterable[str], *, gateway: Gateway | None = None) -> datetime | None:
    """The lists' Refresh button: read each repository now, facts and all, unless anyone pressed
    it for that repository in the last settings.PULLS_REFRESH_COOLDOWN_SECONDS. Those are left
    as a page view leaves them (read only if stale), so a press within the cooldown asks GitHub
    nothing about them. Returns the oldest of those recent presses, for the page to say when
    they were refreshed, or None when no repository was held back."""
    rows = _rows(_unique(repos))
    since = clock.now() - timedelta(seconds=settings.PULLS_REFRESH_COOLDOWN_SECONDS)
    held: list[datetime] = []
    forced: set[int] = set()
    for row in rows.values():
        if row.refreshed_at is not None and row.refreshed_at > since:
            held.append(row.refreshed_at)
        else:
            forced.add(row.pk)
    _read(rows, forced, gateway)
    return min(held) if held else None


def refresh_changed(
    rows: Iterable[Repository], facts: set[int], *, gateway: Gateway | None = None
) -> set[int]:
    """Read these repositories now, however fresh: GitHub said their pull requests changed
    (pulls.events). The facts of those in `facts` (row ids) are read even if the list is as it
    was, which a finished check leaves it. Not a press of Refresh, so it holds none back. Returns
    the row ids GitHub did not answer for."""
    changed = {row.pk: row for row in rows}
    return _read(changed, set(), gateway, changed=set(changed), facts=facts)


def _rows(names: list[str]) -> dict[int, Repository]:
    """The rows of the repositories called `names` (made for names never seen), each once
    however many of its names were given."""
    return {row.pk: row for row in repositories.for_names(names).values()}


@timing.timed("pulls_refresh")
def _read(
    rows: dict[int, Repository],
    forced: set[int],
    gateway: Gateway | None,
    *,
    changed: Set[int] = frozenset(),
    facts: Set[int] = frozenset(),
) -> set[int]:
    """Read the repositories that are stale, `forced` or `changed` (row ids), each under the name
    it has now, and save what came back. A forced one is marked refreshed before it is read, so
    that a press meanwhile is held back. The facts are read when they may have changed, and
    always for a forced one and those in `facts`. Returns the ids of those not read whole."""
    etags: dict[int, str | None] = {}
    for pk, row in rows.items():
        if pk in forced:
            row.refreshed_at = clock.now()
            row.save(update_fields=["refreshed_at"])
        if pk in forced or pk in changed or is_stale(row):
            etags[pk] = row.etag or None
    if not etags:
        return set()
    gateway = gateway or get_gateway()
    saved = _saved(etags)
    names = {pk: rows[pk].full_name for pk in etags}  # the reads touch no database
    installed = housekeeping_state.snapshot()  # nor to choose each repository's token

    def fetch(pk: int) -> _Read:
        try:
            page = gateway.list_open_pulls(names[pk], etags[pk])
        except GitHubError as error:
            return _Read(error=error)
        count = _facts_count(page, saved[pk], pk in forced or pk in facts)
        if not count:
            return _Read(page=page)
        try:
            return _Read(page=page, facts=gateway.row_facts(names[pk], count))
        except GitHubError as error:
            return _Read(page=page, error=error)

    # The pool's threads count their calls and queries towards this request (osaid_review.timing)
    stats = timing.current()

    def fetch_counted(pk: int) -> _Read:
        try:
            with timing.attached(stats), housekeeping_state.using(installed):
                return fetch(pk)
        finally:
            connections.close_all()  # a connection the gateway took after all, back to the pool

    results = list(zip(etags, _executor().map(fetch_counted, etags), strict=True))
    for pk, result in results:
        # (an earlier answer may have shown this row to be another: then it is gone, and its
        # list was that one's, saved under it by `learn`, or goes unsaved until the next read)
        row = rows[pk]
        if result.page is None:
            _record_failure(row)
            continue
        row = _apply(row, result.page)
        if result.facts is not None:
            _save_facts(row, result.facts)
    return {pk for pk, result in results if result.error is not None}


@dataclass(frozen=True)
class SyncStatus:
    """What the page says about its data."""

    as_of: datetime | None  # the oldest copy shown; None when nothing has been read yet
    failed_as_of: datetime | None  # the oldest copy among repositories that could not be read
    failed: bool


def status(repos: Iterable[str]) -> SyncStatus:
    rows = list({row.pk: row for row in repositories.named_many(repos).values()}.values())
    fetched = [r.fetched_at for r in rows if r.fetched_at]
    failing = [r for r in rows if r.last_error_at]
    failed_times = [r.fetched_at for r in failing if r.fetched_at]
    return SyncStatus(
        as_of=min(fetched) if fetched else None,
        failed_as_of=min(failed_times) if failed_times else None,
        failed=bool(failing),
    )
