"""A gateway that reads invented data from a file and never touches the network.

The data file (fixtures/github.toml) holds repositories, `.gitmodules` text, pull requests and
the organisations the app is installed in. Every repository has an invented numeric `id`
(GitHub's repository id; one derived from the name stands in for a repository given none), and
may list `former_names`: asked by one of those, the gateway answers as GitHub does after a
rename or a transfer, with the repository under its name now. Who a person is on GitHub (their
teams and permissions) comes in as `Identity` objects, which local mode reads from
config/local_users.toml.

A switch can make every call fail as if GitHub were down. It lives in Django's cache so that it
survives from one request to the next in a running development server.
"""

import hashlib
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from osaid_review import caching

from .fixture_pulls import FixturePullReads
from .gateway import (
    MAX_PARENTS,
    PERMISSION_LEVELS,
    PRIVATE,
    PUBLIC,
    UNKNOWN,
    CannotCheck,
    GitHubUnavailable,
    NotFound,
    PullInfo,
    PullPage,
    RepoInfo,
    at_least,
)

OUTAGE_KEY = "github-fixtures-simulated-outage"


def simulate_outage(on: bool) -> None:
    """Make every FixtureGateway call raise GitHubUnavailable (or stop doing so)."""
    if on:
        caching.set(OUTAGE_KEY, True, None)
    else:
        caching.delete(OUTAGE_KEY)


def outage_active() -> bool:
    return bool(caching.get(OUTAGE_KEY, False))


@dataclass
class Identity:
    """What GitHub says about one person: team slugs ("org/slug") and permission levels by
    repository. Mutable, so a test can change what GitHub says mid-way."""

    teams: set[str] = field(default_factory=set)
    permissions: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.teams = {t.lower() for t in self.teams}
        self.permissions = {repo.lower(): level for repo, level in self.permissions.items()}
        for repo, level in self.permissions.items():
            if level not in PERMISSION_LEVELS:
                raise ImproperlyConfigured(f"{repo}: {level!r} is not a permission level.")


@dataclass
class FixtureRepo:
    info: RepoInfo
    installed: bool
    # ref -> the text of .gitmodules at that ref
    gitmodules: dict[str, str] = field(default_factory=dict)


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def invented_id(full_name: str) -> int:
    """The id of a fixture repository whose data gives none: the same for the same name, and
    clear of the ids the data file gives (which are below 100,000,000)."""
    digest = hashlib.sha256(full_name.lower().encode()).hexdigest()
    return 100_000_000 + int(digest[:8], 16) % 900_000_000


def _time(row: dict[str, Any], now: datetime) -> datetime:
    if "updated_at" in row:
        value = row["updated_at"]
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    # "updated_hours_ago" keeps the demo looking recent however long ago it was written
    return now - timedelta(hours=float(row.get("updated_hours_ago", 1)))


def _created(row: dict[str, Any], updated: datetime, now: datetime) -> datetime:
    """When the pull request was opened: "created_at" or "created_hours_ago" when the data says;
    otherwise invented from its number (the same each time), one to thirty days before its last
    update, so that the two orders of a list differ."""
    if "created_at" in row:
        value = row["created_at"]
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if "created_hours_ago" in row:
        return now - timedelta(hours=float(row["created_hours_ago"]))
    digest = hashlib.sha256(str(row["number"]).encode()).hexdigest()
    return updated - timedelta(hours=24 + int(digest[:8], 16) % (29 * 24))


class FixtureGateway(FixturePullReads):
    def __init__(
        self,
        repos: list[FixtureRepo],
        pulls: list[PullInfo],
        installed_orgs: set[str],
        identities: dict[str, Identity],
        pull_data: dict[str, Any] | None = None,
        media_dir: Path | None = None,
        now: datetime | None = None,
    ) -> None:
        self._repos = {r.info.full_name.lower(): r for r in repos}
        # a former name to the repository that had it, for repositories renamed or transferred
        self._renamed: dict[str, FixtureRepo] = {}
        self.pulls = pulls
        self.installed_orgs = {org.lower() for org in installed_orgs}
        self.identities = dict(identities)
        self._setup_pull_reads(pull_data, media_dir, now or datetime.now(UTC))

    # ---- building it from a file

    @classmethod
    def from_path(
        cls,
        path: Path,
        identities: dict[str, Identity],
        now: datetime | None = None,
        pulls_path: Path | None = None,
        demo_path: Path | None = None,
    ) -> "FixtureGateway":
        """`pulls_path` is the file of hand-written pull request histories; without it every
        history is invented from the pull request's name. Its media are in `media/` beside it.
        `demo_path` holds more pull requests (fixtures/github_demo.toml)."""
        with Path(path).open("rb") as handle:
            data = tomllib.load(handle)
        if demo_path is not None:
            with Path(demo_path).open("rb") as handle:
                data["pulls"] = [*data.get("pulls", []), *tomllib.load(handle).get("pulls", [])]
        pull_data = None
        if pulls_path is not None:
            with Path(pulls_path).open("rb") as handle:
                pull_data = tomllib.load(handle)
        return cls.from_data(
            data,
            identities,
            now,
            pull_data=pull_data,
            media_dir=Path(pulls_path).parent / "media" if pulls_path is not None else None,
        )

    @classmethod
    def from_data(
        cls,
        data: dict[str, Any],
        identities: dict[str, Identity],
        now: datetime | None = None,
        pull_data: dict[str, Any] | None = None,
        media_dir: Path | None = None,
    ) -> "FixtureGateway":
        now = now or datetime.now(UTC)
        orgs = {org.lower() for org in data.get("installed_orgs", [])}
        rows = list(data.get("repos", []))
        rows += [
            {"full_name": entry} if isinstance(entry, str) else dict(entry)
            for entry in data.get("public_repos", [])
        ]
        repos, renamed = [], {}
        for row in rows:
            full_name = row["full_name"]
            owner = full_name.split("/", 1)[0]
            parent = row.get("parent")
            info = RepoInfo(
                full_name=full_name,
                private=bool(row.get("private", False)),
                fork=parent is not None,
                parent=parent,
                default_branch=row.get("default_branch", "main"),
                html_url=f"https://github.com/{full_name}",
                owner=owner,
                github_id=int(row.get("id", invented_id(full_name))),
                archived=bool(row.get("archived", False)),
            )
            installed = bool(row.get("installed", owner.lower() in orgs))
            repos.append(FixtureRepo(info, installed, dict(row.get("gitmodules", {}))))
            renamed.update(
                dict.fromkeys((n.lower() for n in row.get("former_names", [])), repos[-1])
            )
        gateway = cls(repos, [], orgs, identities, pull_data, media_dir, now)
        gateway._renamed = renamed
        gateway.pulls = [gateway._pull(row, now) for row in data.get("pulls", [])]
        gateway._shapes = {
            f"{pull.repo}#{pull.number}".lower(): row["shape"]
            for pull, row in zip(gateway.pulls, data.get("pulls", []), strict=True)
            if "shape" in row
        }
        return gateway

    @staticmethod
    def _sha(repo: str, number: int) -> str:
        return hashlib.sha256(f"{repo}#{number}".encode()).hexdigest()[:40]

    def _pull(self, row: dict[str, Any], now: datetime) -> PullInfo:
        repo = self._repo(row["repo"]).info.full_name
        if row.get("head_repo_deleted"):
            head_repo = None
        else:
            head = row.get("head_repo", repo)
            head_repo = (
                self._repos[head.lower()].info.full_name if head.lower() in self._repos else head
            )
        number = int(row["number"])
        updated = _time(row, now)
        return PullInfo(
            repo_id=self._repo(repo).info.github_id,
            repo=repo,
            number=number,
            title=row["title"],
            body=row.get("body", ""),
            author_login=row["author"],
            author_association=row.get("association", "NONE"),
            draft=bool(row.get("draft", False)),
            head_ref=row.get("head_ref", f"change-{number}"),
            head_sha=row.get("head_sha", self._sha(repo, number)),
            head_repo=head_repo,
            base_ref=row.get("base_ref", self._repo(repo).info.default_branch),
            labels=tuple(row.get("labels", [])),
            requested_reviewers=tuple(row.get("requested_reviewers", [])),
            assignees=tuple(row.get("assignees", [])),
            updated_at=updated,
            created_at=_created(row, updated, now),
            html_url=f"https://github.com/{repo}/pull/{number}",
            state=row.get("state", "open"),
            merged=bool(row.get("merged", False)),
        )

    # ---- helpers

    def _down(self) -> None:
        if outage_active():
            raise GitHubUnavailable("GitHub is not reachable (simulated outage).")

    def _repo(self, full_name: str) -> FixtureRepo:
        """The repository by its name, or by a name it had (GitHub redirects those)."""
        repo = self._repos.get(full_name.lower()) or self._renamed.get(full_name.lower())
        if repo is None:
            raise NotFound(full_name)
        return repo

    def _visible(self, full_name: str) -> FixtureRepo:
        """A repository the app can read: public, or private with the app installed. GitHub
        answers 404 for anything else, so there is no telling the two apart."""
        repo = self._repo(full_name)
        if repo.info.private and not repo.installed:
            raise NotFound(full_name)
        return repo

    def visibility(self, full_name: str) -> str:
        """As the live gateway answers: a repository in an organisation the app is not installed
        in is read with a token for public repositories only, so one these fixtures do not list
        is public there; elsewhere an unlisted one is unknown."""
        try:
            repo = self._repo(full_name)
        except NotFound:
            org = full_name.split("/", 1)[0].lower()
            return UNKNOWN if org in self.installed_orgs else PUBLIC
        return PRIVATE if repo.info.private else PUBLIC

    def _identity(self, login: str) -> Identity:
        for known, identity in self.identities.items():
            if _same(known, login):
                return identity
        return Identity()

    # ---- the Gateway interface

    def get_repo(self, full_name: str) -> RepoInfo:
        self._down()
        return self._visible(full_name).info

    def list_owner_repos(self, owner: str) -> list[RepoInfo]:
        """The owner's repositories the app can read (public, or private where it is
        installed), by name. NotFound when it can read none of them, as GitHub's 404."""
        self._down()
        visible = [
            r.info
            for r in self._repos.values()
            if _same(r.info.owner, owner) and (not r.info.private or r.installed)
        ]
        if not visible:
            raise NotFound(owner)
        return sorted(visible, key=lambda info: info.full_name.lower())

    def read_file(self, full_name: str, path: str, ref: str) -> str | None:
        self._down()
        repo = self._visible(full_name)
        if path != ".gitmodules":
            return None
        return repo.gitmodules.get(ref)

    def list_open_pulls(self, full_name: str, etag: str | None) -> PullPage:
        self._down()
        repo = self._visible(full_name)
        pulls = sorted(
            (p for p in self.pulls if p.repo == repo.info.full_name and p.state == "open"),
            key=lambda p: p.updated_at,
            reverse=True,
        )
        # GitHub's ETag changes with the body, which names the repository
        listed = [(p.number, p.title, p.head_sha, p.draft, p.labels, p.assignees) for p in pulls]
        digest = hashlib.sha256(repr((repo.info.full_name, listed)).encode()).hexdigest()
        new_etag = f'"{digest[:16]}"'
        return PullPage(None if etag == new_etag else pulls, new_etag)

    def get_pull(self, full_name: str, number: int) -> PullInfo:
        self._down()
        repo = self._visible(full_name)
        for pull in self.pulls:
            if pull.repo == repo.info.full_name and pull.number == number:
                return pull
        raise NotFound(f"{full_name}#{number}")

    def assignable(self, full_name: str) -> list[str]:
        self._down()
        repo = self._visible(full_name).info.full_name
        return [
            login
            for login in self.identities
            if at_least(self.repo_permission(repo, login, None), "triage")
        ]

    def assign(
        self, full_name: str, number: int, add: Iterable[str], remove: Iterable[str]
    ) -> tuple[str, ...]:
        """What github.assigner asks of GitHub, done to the invented data for as long as this
        process runs. As on GitHub, someone who cannot be assigned is left out, unsaid."""
        self._down()
        repo = self._visible(full_name).info.full_name
        gone = {login.lower() for login in remove}
        can = {login.lower() for login in self.assignable(repo)}
        for index, pull in enumerate(self.pulls):
            if (pull.repo, pull.number) != (repo, number):
                continue
            kept = [login for login in pull.assignees if login.lower() not in gone]
            had = {login.lower() for login in kept}
            kept += [login for login in add if login.lower() in can - had]
            self.pulls[index] = replace(pull, assignees=tuple(kept))
            return self.pulls[index].assignees
        raise NotFound(f"{full_name}#{number}")

    def user_forks(self, login: str, user_token: str | None) -> list[RepoInfo]:
        self._down()
        return [
            replace(r.info, parents=self._parents(r.info))
            for r in self._repos.values()
            if _same(r.info.owner, login) and r.info.fork and (not r.info.private or r.installed)
        ]

    def _parents(self, info: RepoInfo) -> tuple[str, ...]:
        """The parents GitHub's forks query names along with a fork: the parent, then each
        one's parent while it can be read, at most MAX_PARENTS."""
        names: list[str] = []
        parent = info.parent
        while parent and len(names) < MAX_PARENTS:
            names.append(parent)
            above = self._repos.get(parent.lower())
            if above is None or (above.info.private and not above.installed):
                break
            parent = above.info.parent
        return tuple(names)

    def team_membership(self, org: str, team_slug: str, login: str) -> bool:
        self._down()
        if org.lower() not in self.installed_orgs:
            raise CannotCheck(f"osaid-review is not installed in {org}")
        return f"{org}/{team_slug}".lower() in self._identity(login).teams

    def answers_permission(self, full_name: str) -> bool:
        """These fixtures answer a permission without anyone's token."""
        return True

    def repo_permission(self, full_name: str, login: str, user_token: str | None) -> str:
        self._down()
        level = self._identity(login).permissions.get(full_name.lower(), "none")
        # A repository's owner is its administrator: this is why a fork gives nothing
        if _same(full_name.split("/", 1)[0], login) and not at_least(level, "admin"):
            level = "admin"
        # A private fork has its parent's people too, as on GitHub (a public fork does not)
        repo = self._repos.get(full_name.lower())
        if repo is not None and repo.info.private and repo.info.parent:
            inherited = self.repo_permission(repo.info.parent, login, user_token)
            if at_least(inherited, level) and inherited != level:
                level = inherited
        return level
