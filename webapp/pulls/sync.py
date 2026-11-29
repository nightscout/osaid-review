"""The saved copy of each repository's open pull requests, and keeping it fresh.

A repository is read again once its copy is older than settings.PULLS_FRESH_SECONDS (or when
asked to), with the saved ETag so an unchanged list costs almost nothing. Reads run in a small
thread pool and touch no database; every write happens on the calling thread. A pull request
that is no longer in a complete open list is marked closed, never deleted: runs refer to it. If
GitHub cannot be reached the saved copy stays and the failure is recorded, for the page to say so.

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
settings.PULLS_REFRESH_COOLDOWN_SECONDS, whoever presses it: the time is saved on RepoSync, so
every worker and every person shares it.
"""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models.functions import Lower

from github import GitHubError, PullInfo, PullPage, get_gateway
from github.gateway import Gateway, RowFactsPage

from . import clock
from .models import PullRequest, RepoSync

MAX_WORKERS = 8


@dataclass(frozen=True)
class _Read:
    """What one repository's reads came back with. `page` and `error` are the open list's (one of
    them is set); `facts` is None when they could not be read."""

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


def _sync_row(repo: str) -> RepoSync | None:
    return RepoSync.objects.filter(repo__iexact=repo).first()


def is_stale_at(moment: datetime | None) -> bool:
    """Whether something read at `moment` is older than a copy is trusted for."""
    if moment is None:
        return True
    return clock.now() - moment >= timedelta(seconds=settings.PULLS_FRESH_SECONDS)


def is_stale(row: RepoSync | None) -> bool:
    return row is None or is_stale_at(row.fetched_at)


def store_pull(info: PullInfo) -> PullRequest:
    """Save one pull request as GitHub described it (a new one or an update)."""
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
        "updated_at": info.updated_at,
        "html_url": info.html_url,
        "state": info.state,
        "merged": info.merged,
        "seen_at": clock.now(),
    }
    existing = PullRequest.objects.filter(repo__iexact=info.repo, number=info.number).first()
    if existing is None:
        return PullRequest.objects.create(repo=info.repo, number=info.number, **values)
    for field, value in values.items():
        setattr(existing, field, value)
    existing.save()
    return existing


def _apply(repo: str, page: PullPage) -> None:
    sync = _sync_row(repo) or RepoSync(repo=repo)
    now = clock.now()
    with transaction.atomic():
        if page.pulls is not None:
            for info in page.pulls:
                store_pull(info)
            if page.complete:
                # Only a whole list can say a pull request is gone; a cut-off one cannot
                listed = {info.number for info in page.pulls}
                gone = PullRequest.objects.filter(repo__iexact=repo, state="open").exclude(
                    number__in=listed
                )
                gone.update(state="closed")
        sync.etag = page.etag or ""
        sync.fetched_at = now
        sync.last_error_at = None
        sync.save()


def _save_facts(repo: str, page: RowFactsPage) -> None:
    """Keep what GitHub said about each open pull request it knows. A pull request it did not
    mention keeps its old facts."""
    now = clock.now()
    with transaction.atomic():
        for number, facts in page.facts.items():
            PullRequest.objects.filter(repo__iexact=repo, number=number, state="open").update(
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


def _saved(repos: Iterable[str]) -> dict[str, _Saved]:
    """What is saved of each repository's open pull requests, in one query."""
    names = {repo.lower(): repo for repo in repos}
    pulls: dict[str, dict[int, tuple[str, datetime]]] = {key: {} for key in names}
    due = dict.fromkeys(names, False)
    oldest = clock.now() - timedelta(seconds=settings.PULLS_FACTS_SECONDS)
    rows = (
        PullRequest.objects.annotate(lowered=Lower("repo"))
        .filter(lowered__in=list(names), state="open")
        .values_list("lowered", "number", "head_sha", "updated_at", "facts_sha", "facts_at")
    )
    for key, number, head, updated, facts_sha, facts_at in rows:
        pulls[key][number] = (head, updated)
        if facts_at is None or facts_sha != head or updated > facts_at or facts_at <= oldest:
            due[key] = True
    return {repo: _Saved(pulls[key], due[key]) for key, repo in names.items()}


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


def _record_failure(repo: str) -> None:
    sync = _sync_row(repo) or RepoSync(repo=repo)
    sync.last_error_at = clock.now()
    sync.save()


def refresh(repos: Iterable[str], *, force: bool = False, gateway: Gateway | None = None) -> None:
    """Read the open pull requests of each repository whose copy is stale (all of them, and
    their facts whatever their age, when `force`), in parallel, and save them. Never raises for
    a GitHub failure."""
    wanted = _unique(repos)
    _read(wanted, set(wanted) if force else set(), gateway)


def press_refresh(repos: Iterable[str], *, gateway: Gateway | None = None) -> datetime | None:
    """The lists' Refresh button: read each repository now, facts and all, unless anyone pressed
    it for that repository in the last settings.PULLS_REFRESH_COOLDOWN_SECONDS. Those are left
    as a page view leaves them (read only if stale), so a press within the cooldown asks GitHub
    nothing about them. Returns the oldest of those recent presses, for the page to say when
    they were refreshed, or None when no repository was held back."""
    wanted = _unique(repos)
    since = clock.now() - timedelta(seconds=settings.PULLS_REFRESH_COOLDOWN_SECONDS)
    held: list[datetime] = []
    forced: set[str] = set()
    for repo in wanted:
        row = _sync_row(repo)
        if row is not None and row.refreshed_at is not None and row.refreshed_at > since:
            held.append(row.refreshed_at)
        else:
            forced.add(repo)
    _read(wanted, forced, gateway)
    return min(held) if held else None


def _read(wanted: list[str], forced: set[str], gateway: Gateway | None) -> None:
    """Read the repositories that are stale or `forced`, and save what came back. A forced one
    is marked refreshed before it is read, so that a press meanwhile is held back."""
    etags: dict[str, str | None] = {}
    for repo in wanted:
        row = _sync_row(repo)
        if repo in forced:
            if row is None:
                row = RepoSync.objects.create(repo=repo, refreshed_at=clock.now())
            else:
                row.refreshed_at = clock.now()
                row.save(update_fields=["refreshed_at"])
        if repo in forced or is_stale(row):
            etags[repo] = (row.etag or None) if row else None
    if not etags:
        return
    gateway = gateway or get_gateway()
    saved = _saved(etags)

    def fetch(repo: str) -> _Read:
        try:
            page = gateway.list_open_pulls(repo, etags[repo])
        except GitHubError as error:
            return _Read(error=error)
        count = _facts_count(page, saved[repo], repo in forced)
        if not count:
            return _Read(page=page)
        try:
            return _Read(page=page, facts=gateway.row_facts(repo, count))
        except GitHubError:
            return _Read(page=page)

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(etags))) as pool:
        results = list(zip(etags, pool.map(fetch, etags), strict=True))
    for repo, result in results:
        if result.page is None:
            _record_failure(repo)
            continue
        _apply(repo, result.page)
        if result.facts is not None:
            _save_facts(repo, result.facts)


@dataclass(frozen=True)
class SyncStatus:
    """What the page says about its data."""

    as_of: datetime | None  # the oldest copy shown; None when nothing has been read yet
    failed_as_of: datetime | None  # the oldest copy among repositories that could not be read
    failed: bool


def status(repos: Iterable[str]) -> SyncStatus:
    wanted = {r.lower() for r in repos}
    rows = (
        RepoSync.objects.annotate(lowered=Lower("repo")).filter(lowered__in=wanted)
        if wanted
        else []
    )
    fetched = [r.fetched_at for r in rows if r.fetched_at]
    failing = [r for r in rows if r.last_error_at]
    failed_times = [r.fetched_at for r in failing if r.fetched_at]
    return SyncStatus(
        as_of=min(fetched) if fetched else None,
        failed_as_of=min(failed_times) if failed_times else None,
        failed=bool(failing),
    )
