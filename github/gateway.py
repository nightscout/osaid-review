"""The one interface for everything the app asks of GitHub.

Views, the registry and the access rules talk to a `Gateway` and never to HTTP. A gateway
reads invented fixtures (local mode) or the real GitHub API; nothing above it changes.
Repository names are compared without regard to case, and a gateway returns each in GitHub's
canonical case.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

# GitHub's own words are normalised to these: "pull" is read, "push" is write.
PERMISSION_LEVELS = ("none", "read", "triage", "write", "maintain", "admin")
_GITHUB_WORDS = {"pull": "read", "push": "write"}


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


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    private: bool
    fork: bool
    parent: str | None
    default_branch: str
    html_url: str
    owner: str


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


@dataclass(frozen=True)
class PullPage:
    """`pulls` is None when GitHub said "not modified" for the etag that was sent.

    `complete` is False when the list was cut short (a repository with more open pull requests
    than a gateway will page through): a pull request missing from it may still be open.
    """

    pulls: list[PullInfo] | None
    etag: str | None
    complete: bool = True


class Gateway(Protocol):
    def get_repo(self, full_name: str) -> RepoInfo:
        """Raises NotFound or GitHubUnavailable."""
        ...

    def read_file(self, full_name: str, path: str, ref: str) -> str | None:
        """A text file at a ref, or None when there is no such file."""
        ...

    def list_open_pulls(self, full_name: str, etag: str | None) -> PullPage: ...

    def get_pull(self, full_name: str, number: int) -> PullInfo: ...

    def user_forks(self, login: str, user_token: str | None) -> list[RepoInfo]:
        """Repositories the person owns that are forks. A private one only where the app is
        installed."""
        ...

    def team_membership(self, org: str, team_slug: str, login: str) -> bool:
        """Raises CannotCheck when the app is not installed in `org`."""
        ...

    def repo_permission(self, full_name: str, login: str, user_token: str | None) -> str:
        """One of PERMISSION_LEVELS."""
        ...
