"""The one interface for everything the app asks of GitHub.

Views, the registry and the access rules talk to a `Gateway` and never to HTTP. A gateway
reads invented fixtures (local mode) or the real GitHub API; nothing above it changes.
Repository names are compared without regard to case, and a gateway returns each in GitHub's
canonical case. Where GitHub says a repository's numeric id along with what was asked anyway, the
gateway passes it on (`RepoInfo.github_id`, `PullInfo.repo_id`, `RowFactsPage.repo_id`), so a
renamed or transferred repository is recognised; no call is ever made only to learn it.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Protocol
from urllib.parse import urlsplit

# GitHub's own words are normalised to these: "pull" is read, "push" is write.
PERMISSION_LEVELS = ("none", "read", "triage", "write", "maintain", "admin")
_GITHUB_WORDS = {"pull": "read", "push": "write"}


# What Gateway.visibility answers
PUBLIC = "public"
PRIVATE = "private"
UNKNOWN = "unknown"


class GitHubError(Exception):
    """Base of what a gateway raises."""


class NotFound(GitHubError):
    """GitHub answered 404. For a repository that means private or non-existent: GitHub does
    not say which, so neither can this tool."""


class GitHubUnavailable(GitHubError):
    """GitHub could not be reached or answered with a server error."""


class CannotCheck(GitHubError):
    """A rule cannot be evaluated here, for example a team rule in an organisation where the
    app is not installed. `reason` is a plain sentence fragment."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def normalise_permission(word: str | None) -> str:
    """GitHub's name for a permission as one of PERMISSION_LEVELS; anything unknown is none."""
    word = (word or "none").lower()
    word = _GITHUB_WORDS.get(word, word)
    return word if word in PERMISSION_LEVELS else "none"


def at_least(actual: str, wanted: str) -> bool:
    """Whether permission `actual` is at or above `wanted` (read < triage < write < ...)."""
    return PERMISSION_LEVELS.index(normalise_permission(actual)) >= PERMISSION_LEVELS.index(
        normalise_permission(wanted)
    )


# How far up a fork's parents are followed: fork resolution (pulls.membership) walks no further,
# and user_forks says this many along with each fork (RepoInfo.parents)
MAX_PARENTS = 3


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    private: bool
    fork: bool
    parent: str | None
    default_branch: str
    html_url: str
    owner: str
    # The parent, its parent and so on, nearest first, at most MAX_PARENTS, when GitHub said them
    # along with the repository (user_forks does); a parent that cannot be read ends it. None
    # when they were not said, and are asked for one at a time.
    parents: tuple[str, ...] | None = None
    # GitHub's numeric id of the repository, when it was said (None: not known)
    github_id: int | None = None
    # Archived (read-only on GitHub), when it was said
    archived: bool = False


@dataclass(frozen=True)
class PullInfo:
    repo: str
    number: int
    title: str
    body: str
    author_login: str
    author_association: str
    draft: bool
    head_ref: str
    head_sha: str
    head_repo: str | None  # None when the head repository was deleted
    base_ref: str
    labels: tuple[str, ...]
    updated_at: datetime  # timezone-aware
    html_url: str
    state: str  # open or closed
    merged: bool
    # GitHub's numeric id of `repo` (the base repository), when it was said
    repo_id: int | None = None
    # Logins asked to review (not teams)
    requested_reviewers: tuple[str, ...] = ()
    # When it was opened (timezone-aware); None when the source did not say
    created_at: datetime | None = None
    # Logins it is assigned to
    assignees: tuple[str, ...] = ()


@dataclass(frozen=True)
class PullPage:
    """`pulls` is None when GitHub said "not modified" for the etag that was sent.

    `complete` is False when the list was cut short (a repository with more open pull requests
    than a gateway will page through): a pull request missing from it may still be open.
    """

    pulls: list[PullInfo] | None
    etag: str | None
    complete: bool = True


class CoreReads(Protocol):
    def get_repo(self, full_name: str) -> RepoInfo:
        """Raises NotFound or GitHubUnavailable."""
        ...

    def read_file(self, full_name: str, path: str, ref: str) -> str | None:
        """A text file at a ref, or None when there is no such file."""
        ...

    def list_open_pulls(self, full_name: str, etag: str | None) -> PullPage: ...

    def get_pull(self, full_name: str, number: int) -> PullInfo: ...

    def assignable(self, full_name: str) -> list[str]:
        """The logins the repository's pull requests can be assigned to: those with write or
        triage access, and its organisation's members who can read it. (GitHub also takes anyone
        who commented on the pull request, whom this does not list.) Raises NotFound or
        GitHubUnavailable."""
        ...

    def list_owner_repos(self, owner: str) -> list[RepoInfo]:
        """Every repository of an organisation (or a user) the app can read: a private one only
        where the app is installed in it. Raises NotFound for an owner with none it can read,
        or GitHubUnavailable."""
        ...

    def user_forks(self, login: str, user_token: str | None) -> list[RepoInfo]:
        """Repositories the person owns that are forks, each with its `parents`. A private one
        only where the app is installed."""
        ...

    def team_membership(self, org: str, team_slug: str, login: str) -> bool:
        """Raises CannotCheck when the app is not installed in `org`."""
        ...

    def repo_permission(self, full_name: str, login: str, user_token: str | None) -> str:
        """One of PERMISSION_LEVELS."""
        ...

    def answers_permission(self, full_name: str) -> bool:
        """Whether repo_permission answers for anyone without their own token (user_token None)
        as it would with it, from what this setup already holds: never asks GitHub."""
        ...

    def visibility(self, full_name: str) -> str:
        """Whether the repository is public (PUBLIC), private (PRIVATE), or not known here
        (UNKNOWN), from what this setup already holds: never asks GitHub. Only a PUBLIC answer
        lets someone see it without their own read access being checked (accounts.repo_access),
        so a gateway that cannot be sure answers UNKNOWN."""
        ...


# ---------------------------------------------------------------- what the pull request page reads
#
# Everything below is read when a page opens (never saved, except RowFacts on PullRequest).
# Bodies of comments, reviews and descriptions come as GitHub's own HTML rendering, unsanitised:
# whoever shows one must pass it through the sanitiser first. Every list is oldest first unless
# it says otherwise. Times are timezone-aware. A `complete` flag is False when a cap or a page
# that would not load cut a list short.


@dataclass(frozen=True)
class PullDetail:
    """One pull request as its page needs it: PullInfo plus what only the single-pull read has."""

    info: PullInfo
    body_html: str  # GitHub's rendering of the description, unsanitised; "" when there is none
    created_at: datetime
    additions: int
    deletions: int
    changed_files: int
    commits: int
    comments: int  # conversation comments plus comments on the code
    merged_at: datetime | None = None
    closed_at: datetime | None = None


@dataclass(frozen=True)
class Commit:
    sha: str  # all 40 characters
    message: str  # the whole message; the first line is the title
    author_login: str  # the GitHub account of the commit's author, "" when none matches
    author_name: str  # the git author name
    authored_at: datetime
    committed_at: datetime
    parents: tuple[str, ...]


# kinds of TimelineEvent
COMMENT = "comment"
REVIEW = "review"
COMMITTED = "commit"
FORCE_PUSH = "force_push"
MERGED = "merged"
CLOSED = "closed"
REOPENED = "reopened"
READY = "ready_for_review"
TO_DRAFT = "converted_to_draft"
TIMELINE_KINDS = (COMMENT, REVIEW, COMMITTED, FORCE_PUSH, MERGED, CLOSED, REOPENED, READY, TO_DRAFT)

# GitHub's review states, lower case
REVIEW_STATES = ("approved", "changes_requested", "commented", "dismissed")


@dataclass(frozen=True)
class TimelineEvent:
    """One entry of a pull request's conversation. Which fields mean something depends on
    `kind`; the others keep their defaults."""

    kind: str  # one of TIMELINE_KINDS
    at: datetime
    actor: str = ""  # login; "" for a commit whose author matches no account
    actor_is_bot: bool = False
    body_html: str = ""  # comment, review: unsanitised
    html_url: str = ""  # comment, review: the entry on github.com
    review_state: str = ""  # review: one of REVIEW_STATES
    review_comments: int = 0  # review: how many comments on the code it carried
    sha: str = ""  # commit: its SHA; force_push: the head after the push
    before_sha: str = ""  # force_push: the head before
    message: str = ""  # commit: the whole message
    author_name: str = ""  # commit: the git author name (shown when `actor` is "")
    checks: str = ""  # commit: the rollup of its checks, one of ROLLUP_STATES, "" if none


@dataclass(frozen=True)
class Timeline:
    events: tuple[TimelineEvent, ...]  # oldest first
    complete: bool = True


# FileChange.status
FILE_STATUSES = ("added", "modified", "removed", "renamed", "copied", "changed", "unchanged")


@dataclass(frozen=True)
class FileChange:
    path: str
    previous_path: str  # a renamed or copied file's old path, else ""
    status: str  # one of FILE_STATUSES
    additions: int
    deletions: int
    patch: str | None  # the unified diff's hunks; None when GitHub sends none (binary, too large)


@dataclass(frozen=True)
class FileList:
    files: tuple[FileChange, ...]  # in GitHub's order
    complete: bool = True


@dataclass(frozen=True)
class CommitDiff:
    commit: Commit
    files: FileList


@dataclass(frozen=True)
class ThreadComment:
    author: str
    body_html: str  # unsanitised
    created_at: datetime
    html_url: str
    review_id: int | None  # the review it was submitted with (TimelineEvent has no id: count only)


@dataclass(frozen=True)
class ReviewThread:
    """A conversation on a line of code."""

    path: str
    line: int | None  # its line in the pull request's current diff; None when outdated
    original_line: int | None  # its line in the diff of `commit_sha`, where it was written
    side: str  # "RIGHT" (the new file) or "LEFT" (the old)
    resolved: bool
    outdated: bool
    commit_sha: str  # the commit the first comment was written on
    comments: tuple[ThreadComment, ...]  # oldest first; never empty

    @property
    def html_url(self) -> str:
        return self.comments[0].html_url if self.comments else ""


# CheckRun.status and .conclusion, as GitHub words them (lower case)
CHECK_STATUSES = ("queued", "in_progress", "completed", "waiting", "requested", "pending")
CHECK_CONCLUSIONS = (
    "success",
    "failure",
    "neutral",
    "cancelled",
    "skipped",
    "timed_out",
    "action_required",
    "stale",
    "startup_failure",
)
# StatusContext.state
STATUS_STATES = ("success", "failure", "error", "pending")
# RowFacts.checks and TimelineEvent.checks: GitHub's rollup of every check and status of a commit
ROLLUP_STATES = ("success", "failure", "pending")


@dataclass(frozen=True)
class CheckRun:
    id: int  # for a GitHub Actions job this is also its job id
    name: str  # the job's or check's name
    workflow: str  # the Actions workflow's name, else the app's name; "" when unknown
    status: str  # one of CHECK_STATUSES
    conclusion: str  # one of CHECK_CONCLUSIONS once completed, else ""
    started_at: datetime | None
    completed_at: datetime | None
    html_url: str  # the check's page on github.com
    is_actions: bool  # a GitHub Actions job: its steps and log can be read
    annotation_count: int
    title: str = ""  # the check's own one-line summary (output.title), plain text


@dataclass(frozen=True)
class StatusContext:
    """A commit status (the older API some services still use)."""

    context: str
    state: str  # one of STATUS_STATES
    description: str
    target_url: str  # any host: shown as a link the person may follow, never fetched
    updated_at: datetime | None


@dataclass(frozen=True)
class CommitChecks:
    sha: str
    runs: tuple[CheckRun, ...]  # the latest attempt of each check only
    statuses: tuple[StatusContext, ...]  # the latest of each context only
    awaiting_approval: int = 0  # workflow runs at this commit waiting for a maintainer to approve
    approval_url: str = ""  # where they are approved on github.com, when there are any


@dataclass(frozen=True)
class Annotation:
    path: str
    start_line: int
    end_line: int
    level: str  # failure | warning | notice
    message: str
    title: str = ""


@dataclass(frozen=True)
class Step:
    number: int
    name: str
    status: str  # one of CHECK_STATUSES
    conclusion: str  # one of CHECK_CONCLUSIONS once completed, else ""
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True)
class JobLog:
    """The end of a GitHub Actions job's log, as GitHub serves it: every step's lines one after
    the other, each line (but the rare continuation of one) starting with its timestamp. Colour
    codes and carriage returns are taken out; nothing else is changed, so the lines are counted
    as GitHub counts them."""

    lines: tuple[str, ...]
    cut: bool  # the log's first lines were not kept: lines[0] is not its first line


# RowFacts.review: GitHub's review decision, lower case
REVIEW_DECISIONS = ("approved", "changes_requested", "review_required")


@dataclass(frozen=True)
class Participant:
    """Someone other than the author who reviewed or commented on a pull request, and where
    their reviews leave them: their latest approval or request for changes, else "commented"."""

    login: str
    stance: str  # one of STANCES


STANCES = ("approved", "changes_requested", "commented")


@dataclass(frozen=True)
class RowFacts:
    """What a row of the pull request lists shows beyond PullInfo, for one open pull request."""

    number: int
    head_sha: str
    checks: str  # one of ROLLUP_STATES, "" when the head commit has no checks
    failed: int  # checks and statuses at the head that failed (failure, timed_out, error, ...)
    running: int  # queued, in progress, waiting or pending
    passed: int  # succeeded, or ended neutral or skipped
    review: str  # one of REVIEW_DECISIONS, or ""
    comments: int
    additions: int
    deletions: int
    # People, not bots, those who approved or asked for changes first, then those who commented,
    # each in the order they first took part
    people: tuple[Participant, ...] = ()


@dataclass(frozen=True)
class RowFactsPage:
    facts: dict[int, RowFacts]  # by pull request number
    complete: bool = True
    # The repository as GitHub named it in the answer, and its numeric id, when it said them
    full_name: str = ""
    repo_id: int | None = None


# Images and videos in descriptions and comments, fetched for the media proxy
MEDIA_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "video/mp4",
    "video/quicktime",
    "video/webm",
}


@dataclass
class Media:
    """One image or video, or the part of one a Range header asked for. `chunks` must be read
    or `close()`d. `content_type` is always one of MEDIA_TYPES (anything else raised NotFound)."""

    status: int  # 200, or 206 for a range
    content_type: str
    chunks: Iterator[bytes]
    length: int | None  # the bytes `chunks` will yield, when known
    content_range: str = ""  # for a 206: "bytes start-end/total"
    close: Callable[[], None] = lambda: None


class PullReads(Protocol):
    """The reads behind the pull request tabs and lists. Every method raises NotFound (no such
    pull request, commit or check, or one osaid-review cannot read) or GitHubUnavailable."""

    def get_pull_detail(self, full_name: str, number: int) -> PullDetail: ...

    def pull_timeline(self, full_name: str, number: int) -> Timeline: ...

    def pull_commits(self, full_name: str, number: int) -> list[Commit]:
        """Oldest first, at most 250 (GitHub's own limit)."""
        ...

    def pull_files(self, full_name: str, number: int) -> FileList:
        """Every file the pull request changes, against its base."""
        ...

    def commit_diff(self, full_name: str, sha: str) -> CommitDiff:
        """One commit and the files it changes (against its first parent)."""
        ...

    def compare_files(self, full_name: str, base_sha: str, head_sha: str) -> FileList:
        """The files changed from `base_sha` to `head_sha` (for a range of a pull request's
        commits: the first one's parent to the last one)."""
        ...

    def review_threads(self, full_name: str, number: int) -> list[ReviewThread]: ...

    def commit_checks(self, full_name: str, sha: str) -> CommitChecks: ...

    def check_annotations(self, full_name: str, check_id: int) -> list[Annotation]:
        """At most 50."""
        ...

    def job_steps(self, full_name: str, job_id: int) -> list[Step]: ...

    def job_log(self, full_name: str, job_id: int) -> JobLog | None:
        """The end of an Actions job's log. None when there is no log (the job has not started,
        or the log has expired)."""
        ...

    def row_facts(self, full_name: str, count: int | None = None) -> RowFactsPage:
        """Facts for the repository's open pull requests, most recently updated first: at most
        `count` of them (the open count the list just gave, so that the query is no larger than
        it needs to be), or when `count` is None as many as list_open_pulls pages through. A
        `count` below 1 asks GitHub nothing and finds nothing."""
        ...

    def fetch_media(self, url: str, byte_range: str | None = None) -> Media:
        """An image or video at a URL `media_url_allowed` accepts, with no credential sent; a
        redirect is followed only to a URL `media_redirect_allowed` accepts. `byte_range` is the
        browser's Range header, passed on. Raises NotFound for any other URL, a type outside
        MEDIA_TYPES, a file larger than the proxy's limit or a missing file."""
        ...

    def download_tarball(self, full_name: str, sha: str, max_bytes: int, out: BinaryIO) -> None:
        """The repository's files at commit `sha`, as GitHub's gzipped tarball, written to `out`
        as it arrives (nothing is written before the download is known to exist). Raises
        NotFound (no such repository or commit, or one osaid-review cannot read), the client's
        DownloadTooLarge past `max_bytes`, or GitHubUnavailable."""
        ...


class Gateway(CoreReads, PullReads, Protocol):
    """Everything the app asks of GitHub."""


# ---------------------------------------------------------------- where media may come from

# Hosts GitHub serves the images and videos of descriptions and comments from. Nothing else is
# ever fetched for the media proxy, and no credential is sent to any of them.
MEDIA_HOSTS = frozenset(
    {
        "camo.githubusercontent.com",
        "private-user-images.githubusercontent.com",
        "user-images.githubusercontent.com",
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
        "avatars.githubusercontent.com",
    }
)
# On github.com itself only attachments, which redirect to one of the hosts above or to S3
_ATTACHMENT_PATH = re.compile(r"/user-attachments/assets/[\w-]+|/[\w.-]+/[\w.-]+/assets/[\w/-]+")
_ASSET_BUCKET = re.compile(r"github-production-user-asset-[0-9a-f]+\.s3\.amazonaws\.com")


def _https_parts(url: str):
    """The split URL when it is plain https on the default port with no credentials, else None."""
    if not isinstance(url, str) or len(url) > 4096:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        return None
    return parts


def media_url_allowed(url: str) -> bool:
    """Whether the media proxy may fetch `url` (as found in GitHub's HTML)."""
    parts = _https_parts(url)
    if parts is None:
        return False
    host = (parts.hostname or "").lower()
    if host in MEDIA_HOSTS:
        return True
    return host == "github.com" and bool(_ATTACHMENT_PATH.fullmatch(parts.path))


def media_redirect_allowed(url: str) -> bool:
    """Whether a redirect met while fetching media may be followed to `url`."""
    parts = _https_parts(url)
    if parts is None:
        return False
    host = (parts.hostname or "").lower()
    return host in MEDIA_HOSTS or bool(_ASSET_BUCKET.fullmatch(host))
