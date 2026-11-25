"""The rows and blocks of the pull request pages, built as plain objects for the templates.
Nothing here names a project or a strategy: everything comes from the registry."""

from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.db.models.functions import Lower

from accounts.access import Decision
from registry.model import Project, Registry

from . import text
from .access import Action, action_for
from .discovery import RepoEntry, project_repos
from .membership import Listings, Member
from .models import PullRequest


@dataclass(frozen=True)
class Filters:
    repo: str = ""
    author: str = ""
    hide_drafts: bool = False

    @classmethod
    def from_query(cls, query) -> "Filters":
        return cls(
            repo=query.get("repo", "").strip(),
            author=query.get("author", "").strip(),
            hide_drafts=query.get("hide_drafts") == "1",
        )

    @property
    def active(self) -> bool:
        return bool(self.repo or self.author or self.hide_drafts)

    def keeps(self, pr: PullRequest) -> bool:
        if self.hide_drafts and pr.draft:
            return False
        return not (self.author and pr.author_login.lower() != self.author.lower())


@dataclass(frozen=True)
class Cell:
    """What one project says about a pull request: its latest test (a later milestone) and what
    the person can do."""

    project: Project
    action: Action
    url: str  # the pull request page as seen from this project

    @property
    def test_url(self) -> str:
        return f"{self.url}#test"


@dataclass(frozen=True)
class Row:
    pr: PullRequest
    cells: tuple[Cell, ...]
    updated: str

    @property
    def url(self) -> str:
        return self.cells[0].url if self.cells else self.pr.path

    @property
    def name_projects(self) -> bool:
        """Several projects share the row, so each cell says which it is about."""
        return len(self.cells) > 1


@dataclass
class Block:
    repo: str
    rows: list[Row]
    also_in: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def open_count(self) -> int:
        return len(self.rows)


@dataclass
class Group:
    key: str
    name: str
    labels: list[str]
    blocks: list[Block]
    empty_repos: list[str]
    empty_text: str


def page_url(pr: PullRequest, project_key: str) -> str:
    return f"{pr.path}?{urlencode({'project': project_key})}"


def open_pulls(repos: list[str]) -> dict[str, list[PullRequest]]:
    """The open pull requests of each repository (key: its lower-case name), newest first."""
    wanted = {r.lower() for r in repos}
    found: dict[str, list[PullRequest]] = {}
    queryset = (
        PullRequest.objects.annotate(lowered=Lower("repo"))
        .filter(lowered__in=wanted, state="open")
        .order_by("-updated_at", "-number")
    )
    for pr in queryset:
        found.setdefault(pr.repo.lower(), []).append(pr)
    return found


def strategy_labels(project: Project) -> list[str]:
    return [s.label for s in project.strategies]


def make_row(
    pr: PullRequest,
    members: list[Member],
    registry: Registry,
    decisions: dict[str, Decision],
    login: str,
) -> Row:
    cells = []
    for member in members:
        project = registry.project(member.project)
        action = action_for(project, member, pr.repo, decisions, login)
        cells.append(Cell(project, action, page_url(pr, project.key)))
    return Row(pr, tuple(cells), text.ago(pr.updated_at))


def _empty_text(project: Project, count: int, others: bool) -> str:
    other = "other " if others else ""
    if count == 1:
        return f"1 {other}{project.name} repository has no open pull requests."
    return f"{count} {other}{project.name} repositories have no open pull requests."


def repos_of(project: Project, listings: Listings) -> list[RepoEntry]:
    return project_repos(project, listings.discovered.get(project.key, ()))


def shown_repos(projects: list[Project], listings: Listings, filters: Filters) -> list[str]:
    """The repositories the page is about to show: every one of the projects', narrowed to the
    one chosen."""
    names: dict[str, str] = {}
    for project in projects:
        for entry in repos_of(project, listings):
            names.setdefault(entry.repo.lower(), entry.repo)
    if filters.repo:
        return [n for key, n in names.items() if key == filters.repo.lower()]
    return list(names.values())


def build_groups(
    projects: list[Project],
    listings: Listings,
    filters: Filters,
    decisions: dict[str, Decision],
    login: str,
    pulls: dict[str, list[PullRequest]],
) -> list[Group]:
    registry = listings.registry
    groups = []
    for project in projects:
        blocks: list[Block] = []
        empty: list[str] = []
        for entry in repos_of(project, listings):
            if filters.repo and entry.repo.lower() != filters.repo.lower():
                continue
            members = [m for m in listings.listing(entry.repo) if m.project == project.key]
            open_pulls_here = pulls.get(entry.repo.lower(), [])
            if not open_pulls_here:
                empty.append(entry.repo)
                continue
            rows = [
                make_row(pr, members, registry, decisions, login)
                for pr in open_pulls_here
                if filters.keeps(pr)
            ]
            if rows:
                also = [
                    registry.project(m.project).name
                    for m in listings.listing(entry.repo)
                    if m.project != project.key
                ]
                blocks.append(Block(entry.repo, rows, also_in=also))
        if filters.active and not blocks:
            continue
        if not blocks and not empty:
            continue
        groups.append(
            Group(
                key=project.key,
                name=project.name,
                labels=strategy_labels(project),
                blocks=blocks,
                empty_repos=empty,
                empty_text=_empty_text(project, len(empty), others=bool(blocks)) if empty else "",
            )
        )
    return groups


def authors(pulls: dict[str, list[PullRequest]], login: str) -> list[str]:
    """For the author filter: the signed-in person first, then everyone else by name."""
    names: dict[str, str] = {login.lower(): login}
    for group in pulls.values():
        for pr in group:
            names.setdefault(pr.author_login.lower(), pr.author_login)
    rest = sorted((n for key, n in names.items() if key != login.lower()), key=str.lower)
    return [login, *rest]
