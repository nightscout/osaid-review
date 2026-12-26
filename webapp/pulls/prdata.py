"""What GitHub says about one pull request, for the tabs of its page.

Every tab reads a few things (the pull request, its head's checks) for the pinned heading, and
then what the tab itself shows. `PullData` reads each thing at most once per request.

The reads every tab's first look needs (the pull request, its conversation, its review threads,
its commits, its files, a commit's checks: `KEPT`) are saved in the database (`KeptRead`), and the
page is drawn from them. One older than its time (`DETAIL`, `CHANGING`, `PER_HEAD`) is still
served, and read again from GitHub after the page is sent (pulls.pagerefresh); the page says when
it was synced, shows that it is checking GitHub, and draws itself again when the check found
something new (`page_sync`). Only a read never made before waits for GitHub. Where
settings.PULLS_PAGE_REFRESH is "inline" (the tests), an old read is read again at once instead,
as the cache's expiry used to do.

What the checks tab opens on demand (a check's annotations, a job's steps and log) and what cannot
change (one commit's diff, the comparison of two commits) stay in the cache for a short while,
under a key that names the commits.

GitHub being unreachable is not an error here. A read that fails returns None and sets
`unavailable`, and the page shows what it has, with a notice. A read GitHub answers "not found"
returns None too, without the notice: the caller knows whether that matters.

Offline local mode keeps nothing: its fixtures are instant, and the simulated outage must show at
once.
"""

import contextlib
import hashlib
import logging
import pickle
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from django.conf import settings
from django.db import IntegrityError, transaction

from github import GitHubUnavailable, NotFound, get_gateway
from github.gateway import (
    Annotation,
    Commit,
    CommitChecks,
    CommitDiff,
    FileList,
    Gateway,
    JobLog,
    PullDetail,
    PullInfo,
    ReviewThread,
    Step,
    Timeline,
)
from osaid_review import caching, timing
from osaid_review.localmode import OFFLINE

from . import clock
from .models import KeptRead, PullRequest

logger = logging.getLogger(__name__)

T = TypeVar("T")

CHANGING = 30  # seconds: what moves while a pull request is open (checks, conversation)
DETAIL = 60  # the pull request itself: its HTML holds image addresses that expire in minutes
PER_HEAD = 600  # the commits and files behind one head commit
FIXED = 3600  # one commit's diff, a comparison of two commits, a finished check's annotations

# The reads saved in the database, which the page is drawn from (the others stay in the cache)
KEPT = frozenset({"detail", "timeline", "threads", "commits", "files", "checks"})
# GitHub's addresses for images in a description or a comment carry a token that expires about
# five minutes after the read. Two reads that differ only in those tokens are the same, unless
# the saved one is old enough for its images to have stopped loading: then the page is drawn
# again, for the images.
_IMAGE_TOKEN = re.compile(r"jwt=[A-Za-z0-9._-]+")
IMAGE_SECONDS = 240

MIN_PREFIX = 7
_MISSING = object()
_DEFERRED = object()


@dataclass(frozen=True)
class PageSync:
    """What the page's heading says about its reads: when the oldest one it shows was read from
    GitHub (None: it shows nothing saved, offline local mode), and whether a check of GitHub was
    started for it (`checking`), which the page then asks about (pr_views.sync_state)."""

    synced_at: datetime | None
    checking: bool
    unavailable: bool
    since: datetime  # when the page began its reads: a check that changed something later counts

    @property
    def words(self) -> str:
        from .pagerefresh import synced_words

        return synced_words(self.synced_at)

    @property
    def seconds_ago(self) -> int:
        if self.synced_at is None:
            return 0
        return max(0, int((clock.now() - self.synced_at).total_seconds()))

    @property
    def since_token(self) -> str:
        return f"{self.since.timestamp():.6f}"


def _comparable(value: Any) -> str:
    return _IMAGE_TOKEN.sub("jwt=", repr(value))


def same_read(old: Any, new: Any, old_fetched_at: datetime | None, at: datetime) -> bool:
    """Whether a read again shows nothing the page would draw differently (pulls.pagerefresh)."""
    if old == new:
        return True
    if _comparable(old) != _comparable(new):
        return False
    return old_fetched_at is not None and (at - old_fetched_at).total_seconds() < IMAGE_SECONDS


def _read_step(data: "PullData", name: str, *args: Any) -> str:
    return f"read_{name}"  # one of the dozen names PullData's reads have


class PullData:
    def __init__(
        self, pr: PullRequest, gateway: Gateway | None = None, *, checking: datetime | None = None
    ) -> None:
        """`checking` (pulls.pagerefresh, when the check was asked for) reads every saved read
        again from GitHub, unless it was saved since, saves the answers, and sets `changed` when
        one differs from what was saved."""
        self.pr = pr
        self.repo = pr.repo
        self.number = pr.number
        self._gateway = gateway or get_gateway()
        self._memo: dict[tuple, Any] = {}
        self._keep = getattr(settings, "LOCAL_MODE", None) != OFFLINE
        self._checking = checking
        self.unavailable = False  # some read could not reach GitHub
        self.stale = False  # some saved read shown is old: GitHub should be checked
        self.changed = False  # `checking`: some read differed from what was saved
        self.synced_at: datetime | None = None  # when the oldest saved read shown was made
        self._read_now: set[str] = set()  # the reads made from GitHub in this request
        self._old: list[tuple[str, tuple]] = []  # the saved reads shown that are old
        self._page_sync: PageSync | None = None
        self.started = clock.now()
        self._cached_only = False
        self.deferred = 0  # reads left for later by `cached_only`, in this request

    @property
    def defers(self) -> bool:
        """Whether a page may leave what the checks tab and the side rail open on demand (a
        check's steps, annotations and log) for after it is sent, and fetch them from the
        browser (pulls.pr_views.rail_checks, check_detail). Not where pages are read at once
        (settings.PULLS_PAGE_REFRESH "inline": the tests), nor in offline local mode, which
        keeps nothing and whose reads are instant."""
        return self._keep and settings.PULLS_PAGE_REFRESH != "inline"

    @contextlib.contextmanager
    def cached_only(self):
        """While open, a read that is not saved in the cache already is not made: it returns None
        and adds one to `deferred`. Only the reads kept in the cache (not `KEPT`) are left out:
        the page's own reads are drawn from the database as ever."""
        before = self._cached_only
        self._cached_only = True
        try:
            yield
        finally:
            self._cached_only = before

    # ---- reading, once per request and briefly across requests

    def _key(self, name: str, args: tuple) -> str:
        # The key leaves the token out, and a hit is served without asking GitHub. That is safe
        # only while every pull request read uses the same token for everyone (App A's, or the
        # one personal token of the local modes), across every process sharing the cache. Reading
        # with a person's own token would serve one person's reads to another: such a read must
        # not be kept here, or its key must name who may see it.
        return caching.key("pulldata", self.repo.lower(), self.number, name, args)

    def _read(self, name: str, seconds: int, call: Callable[..., T], *args: Any) -> T | None:
        memo_key = (name, *args)
        if memo_key in self._memo:
            return self._memo[memo_key]
        if name in KEPT and self._keep and self.pr.pk is not None:
            value = self._read_kept(name, seconds, call, args)
        else:
            value = self._read_cached(name, seconds, call, args)
            if value is _DEFERRED:
                return None  # not remembered: a later read in this request may make it
        self._memo[memo_key] = value
        return value

    @timing.timed(_read_step)
    def _read_cached(self, name: str, seconds: int, call: Callable[..., T], args: tuple) -> Any:
        key = self._key(name, args)
        value = caching.get(key, _MISSING) if self._keep else _MISSING
        if value is _MISSING and self._cached_only:
            self.deferred += 1
            return _DEFERRED
        if value is _MISSING and self.unavailable:
            # GitHub already failed once in this request: a hanging GitHub would otherwise cost
            # a full timeout for every read the page makes
            value = None
        elif value is _MISSING:
            try:
                value = call(*args)
            except GitHubUnavailable:
                self.unavailable = True
                value = None
            except NotFound:
                value = None
            else:
                self._read_now.add(name)
                if self._keep:
                    caching.set(key, value, seconds)
        return value

    # ---- the reads saved in the database

    @staticmethod
    def _row_key(name: str, args: tuple) -> str:
        return hashlib.sha256(repr((name, args)).encode()).hexdigest()

    def _saved(self, key: str) -> tuple[datetime, Any] | None:
        row = (
            KeptRead.objects.filter(pull_id=self.pr.pk, key=key)
            .values_list("fetched_at", "value")
            .first()
        )
        if row is None:
            return None
        try:
            return row[0], pickle.loads(bytes(row[1]))  # noqa: S301 - our own values, saved by _save
        except Exception:  # a value saved by an older deploy, whose classes have changed
            return None

    def _save(self, key: str, name: str, args: tuple, value: Any, at: datetime) -> None:
        fields = {"name": name, "args": list(args), "value": pickle.dumps(value), "fetched_at": at}
        # Another request may save it at the same moment: theirs will do
        with contextlib.suppress(IntegrityError), transaction.atomic():
            KeptRead.objects.update_or_create(pull_id=self.pr.pk, key=key, defaults=fields)

    def _note(self, fetched_at: datetime) -> None:
        if self.synced_at is None or fetched_at < self.synced_at:
            self.synced_at = fetched_at

    @timing.timed(_read_step)
    def _read_kept(self, name: str, seconds: int, call: Callable[..., T], args: tuple) -> Any:
        key = self._row_key(name, args)
        saved = self._saved(key)
        now = clock.now()
        if saved is not None and self._checking is not None:
            if saved[0] >= self._checking:  # read again since the check was asked for
                return saved[1]
        elif saved is not None:
            fetched_at, value = saved
            old = (now - fetched_at).total_seconds() >= seconds
            if not old or self.unavailable or settings.PULLS_PAGE_REFRESH != "inline":
                if old:
                    self.stale = True
                    self._old.append((name, args))
                self._note(fetched_at)
                return value
        if self.unavailable:
            return None
        try:
            value = call(*args)
        except GitHubUnavailable:
            self.unavailable = True
            if saved is None:
                return None
            # The saved read is better than nothing; the page says GitHub could not be reached
            self._note(saved[0])
            return saved[1]
        except NotFound:
            KeptRead.objects.filter(pull_id=self.pr.pk, key=key).delete()
            return None
        self._read_now.add(name)
        if saved is None or not same_read(saved[1], value, saved[0], now):
            self.changed = True
        self._save(key, name, args, value, now)
        self._note(now)
        return value

    @property
    def page_sync(self) -> PageSync:
        """What the heading says about when the page was synced with GitHub. Asked once all the
        page's reads are done (the heading is drawn after them): when one was old, this starts
        the check of GitHub that reads them again (pulls.pagerefresh)."""
        if self._page_sync is None:
            checking = False
            if self.stale and not self.unavailable and self.pr.pk is not None:
                from . import pagerefresh

                checking = pagerefresh.start(self.pr, self._old)
            synced = self.synced_at if self._keep else None
            self._page_sync = PageSync(synced, checking, self.unavailable, self.started)
        return self._page_sync

    # ---- the pull request

    def detail(self) -> PullDetail | None:
        """The pull request as GitHub said it was when last read. When a read made now differs
        from the saved copy in what the page keys on (the head commit, open or closed, merged)
        or shows from the saved copy (who it is assigned to),
        the saved copy is brought up to date in place, so every read after this uses the new
        head: a view reads this first. A saved read is never taken as news: the pull request
        may have moved on since (the lists' sync saves it too)."""
        detail = self._read("detail", DETAIL, self._gateway.get_pull_detail, self.repo, self.number)
        if (
            detail is not None
            and "detail" in self._read_now
            and self.pr.pk is not None
            and self._is_behind(detail.info)
        ):
            from . import sync  # sync imports the gateway; keep this module light to import

            stored = sync.store_pull(detail.info, asked=self.pr.repo)
            if stored.pk == self.pr.pk:
                self.pr.refresh_from_db()
        elif (
            detail is not None
            and "detail" not in self._read_now
            and detail.info.head_sha != self.pr.head_sha
            and ("detail", (self.repo, self.number)) not in self._old
        ):
            # The lists' sync saw a push the saved read has not: check GitHub after the page
            self.stale = True
            self._old.append(("detail", (self.repo, self.number)))
        return detail

    def keep_detail(self, detail: PullDetail) -> None:
        """Take a detail read elsewhere, just now, as `detail()`'s own answer, so the page does
        not read the same address again: lookup.load_pull reads the pull request this way when
        it has no saved copy, and hands its answer over."""
        args = (self.repo, self.number)
        self._memo[("detail", *args)] = detail
        if not self._keep:
            return
        if self.pr.pk is None:
            caching.set(self._key("detail", args), detail, DETAIL)
            return
        now = clock.now()
        self._save(self._row_key("detail", args), "detail", args, detail, now)
        self._note(now)

    def _is_behind(self, info: PullInfo) -> bool:
        saved = self.pr
        return (info.head_sha, info.state, info.merged, list(info.assignees)) != (
            saved.head_sha,
            saved.state,
            saved.merged,
            saved.assignees,
        )

    def timeline(self) -> Timeline | None:
        return self._read("timeline", CHANGING, self._gateway.pull_timeline, self.repo, self.number)

    def threads(self) -> list[ReviewThread] | None:
        return self._read("threads", CHANGING, self._gateway.review_threads, self.repo, self.number)

    def commits(self) -> list[Commit] | None:
        """Oldest first. Kept per head commit: a push or a force-push changes the key."""
        return self._read(
            "commits",
            PER_HEAD,
            lambda repo, number, _head: self._gateway.pull_commits(repo, number),
            self.repo,
            self.number,
            self.pr.head_sha,
        )

    def files(self) -> FileList | None:
        """Every file the pull request changes, against its base, at the current head."""
        return self._read(
            "files",
            PER_HEAD,
            lambda repo, number, _head: self._gateway.pull_files(repo, number),
            self.repo,
            self.number,
            self.pr.head_sha,
        )

    # ---- commits

    def commit_diff(self, sha: str) -> CommitDiff | None:
        return self._read("commit", FIXED, self._gateway.commit_diff, self.repo, sha)

    def compare(self, base_sha: str, head_sha: str) -> FileList | None:
        return self._read(
            "compare", FIXED, self._gateway.compare_files, self.repo, base_sha, head_sha
        )

    def find_commit(self, prefix: str) -> Commit | None:
        """The pull request's commit whose SHA starts with `prefix` (at least 7 hex digits),
        when exactly one does."""
        prefix = (prefix or "").lower()
        if (
            len(prefix) < MIN_PREFIX
            or len(prefix) > 40
            or not all(c in "0123456789abcdef" for c in prefix)
        ):
            return None
        found = [c for c in self.commits() or [] if c.sha.startswith(prefix)]
        return found[0] if len(found) == 1 else None

    # ---- checks

    def checks(self, sha: str) -> CommitChecks | None:
        return self._read("checks", CHANGING, self._gateway.commit_checks, self.repo, sha)

    def head_checks(self) -> CommitChecks | None:
        return self.checks(self.pr.head_sha)

    def annotations(self, check_id: int, *, finished: bool = False) -> list[Annotation] | None:
        return self._read(
            "annotations",
            FIXED if finished else CHANGING,
            self._gateway.check_annotations,
            self.repo,
            check_id,
        )

    def steps(self, job_id: int, *, finished: bool = False) -> list[Step] | None:
        """A finished job's steps do not change (a re-run is another job), so they are kept as
        long as its log."""
        return self._read(
            "steps", FIXED if finished else CHANGING, self._gateway.job_steps, self.repo, job_id
        )

    def job_log(self, job_id: int, *, finished: bool = False) -> JobLog | None:
        """The end of the job's log (at most the last 256 KiB of it, github.live_pulls). A
        finished job's log does not change (a re-run is another job), so it is kept longer. The
        end of the log shown and the links to its lines are both made from this one read."""
        return self._read(
            "log", FIXED if finished else CHANGING, self._gateway.job_log, self.repo, job_id
        )
