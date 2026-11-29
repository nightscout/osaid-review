"""What GitHub says about one pull request, for the tabs of its page.

Every tab reads a few things (the pull request, its head's checks) for the pinned heading, and
then what the tab itself shows. `PullData` reads each thing at most once per request and keeps it
in the cache for a short while, so moving from tab to tab does not read it all again. What cannot
change (one commit's diff, the comparison of two commits, the commits behind a head) is kept
longer, under a key that names the commits.

GitHub being unreachable is not an error here. A read that fails returns None and sets
`unavailable`, and the page shows what it has, with a notice. A read GitHub answers "not found"
returns None too, without the notice: the caller knows whether that matters.

Offline local mode keeps nothing: its fixtures are instant, and the simulated outage must show at
once.
"""

from collections.abc import Callable
from typing import Any, TypeVar

from django.conf import settings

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
from osaid_review import caching
from osaid_review.localmode import OFFLINE

from .models import PullRequest

T = TypeVar("T")

CHANGING = 30  # seconds: what moves while a pull request is open (checks, conversation)
DETAIL = 60  # the pull request itself: its HTML holds image addresses that expire in minutes
PER_HEAD = 600  # the commits and files behind one head commit
FIXED = 3600  # one commit's diff, a comparison of two commits, a finished check's annotations

MIN_PREFIX = 7
_MISSING = object()


class PullData:
    def __init__(self, pr: PullRequest, gateway: Gateway | None = None) -> None:
        self.pr = pr
        self.repo = pr.repo
        self.number = pr.number
        self._gateway = gateway or get_gateway()
        self._memo: dict[tuple, Any] = {}
        self._keep = getattr(settings, "LOCAL_MODE", None) != OFFLINE
        self.unavailable = False  # some read could not reach GitHub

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
        key = self._key(name, args)
        value = caching.get(key, _MISSING) if self._keep else _MISSING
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
                if self._keep:
                    caching.set(key, value, seconds)
        self._memo[memo_key] = value
        return value

    # ---- the pull request

    def detail(self) -> PullDetail | None:
        """The pull request as GitHub says it is now. When that differs from the saved copy in
        what the page keys on (the head commit, open or closed, merged), the saved copy is
        brought up to date in place, so every read after this uses the new head: a view reads
        this first."""
        detail = self._read("detail", DETAIL, self._gateway.get_pull_detail, self.repo, self.number)
        if detail is not None and self.pr.pk is not None and self._is_behind(detail.info):
            from . import sync  # sync imports the gateway; keep this module light to import

            stored = sync.store_pull(detail.info, asked=self.pr.repo)
            if stored.pk == self.pr.pk:
                self.pr.refresh_from_db()
        return detail

    def keep_detail(self, detail: PullDetail) -> None:
        """Take a detail read elsewhere, just now, as `detail()`'s own answer, so the page does
        not read the same address again: lookup.load_pull reads the pull request this way when
        the saved copy is old, and hands its answer over."""
        args = (self.repo, self.number)
        self._memo[("detail", *args)] = detail
        if self._keep:
            caching.set(self._key("detail", args), detail, DETAIL)

    def _is_behind(self, info: PullInfo) -> bool:
        saved = self.pr
        return (info.head_sha, info.state, info.merged) != (
            saved.head_sha,
            saved.state,
            saved.merged,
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

    def steps(self, job_id: int) -> list[Step] | None:
        return self._read("steps", CHANGING, self._gateway.job_steps, self.repo, job_id)

    def job_log(self, job_id: int, *, finished: bool = False) -> JobLog | None:
        """The end of the job's log (at most the last 256 KiB of it, github.live_pulls). A
        finished job's log does not change (a re-run is another job), so it is kept longer. The
        end of the log shown and the links to its lines are both made from this one read."""
        return self._read(
            "log", FIXED if finished else CHANGING, self._gateway.job_log, self.repo, job_id
        )
