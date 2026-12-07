"""The rows of the pull request pages, built as plain objects for the templates: one row per
pull request however many projects list its repository, with a cell for each of those projects.
Nothing here names a project or a strategy: everything comes from the registry."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from accounts.access import Decision
from registry.model import Project, Registry
from runs.models import START_FAILED, TestRun

from . import repositories, text
from .access import Action, action_for
from .discovery import RepoEntry, project_repos
from .membership import Listings, Member, is_through_ancestor
from .models import PullRequest
from .reviews import Reviews, for_row

SORTS = {
    "updated": "Recently updated",
    "needs": "Needs a test first",
    "oldest": "Least recently updated",
}
DEFAULT_SORT = "updated"
MAX_SEARCH_LENGTH = 200


def matches_search(pr: PullRequest, query: str) -> bool:
    """Whether every word of the search appears, without regard to case, in the pull request's
    title, repository ("owner/name", so either part finds it), number (`123`, `#123` or
    `name#123`), author, labels or branch names."""
    words = query.lower().split()
    if not words:
        return True
    haystack = " ".join(
        [
            pr.title,
            pr.repo,
            f"{pr.repo}#{pr.number}",
            pr.author_login,
            pr.head_ref,
            pr.base_ref,
            *(str(label) for label in pr.labels),
        ]
    ).lower()
    return all(word in haystack for word in words)


def in_branches(entry: RepoEntry, pr: PullRequest) -> bool:
    """Whether a pull request is into a branch its project follows the repository on: any, for
    a repository that follows none (the root, an extra repository, a submodule with no
    `branch =`)."""
    return not entry.branches or pr.base_ref in entry.branches


def reviewing(registry: Registry, listings: Listings, login: str) -> set[str]:
    """The keys of the projects with an open pull request, among those they show (its repository
    listed, into a branch followed), that GitHub has asked `login` to review. As saved by the
    last read of each repository."""
    wanted = login.lower()
    if not wanted:
        return set()
    asked = PullRequest.objects.filter(state="open").exclude(requested_reviewers=[])
    asked = asked.select_related("repository")
    pulls = [
        pr for pr in asked if wanted in (name.lower() for name in pr.requested_reviewers or [])
    ]
    keys: set[str] = set()
    for project in registry.projects:
        entries = {e.repo.lower(): e for e in repos_of(project, listings)}
        for pr in pulls:
            entry = entries.get(listings.current(pr.repo).lower())
            if entry is not None and in_branches(entry, pr):
                keys.add(project.key)
                break
    return keys


def your_projects(
    registry: Registry,
    decisions: dict[str, Decision],
    login: str = "",
    listings: Listings | None = None,
) -> list[Project]:
    """Your projects (the home page, and the API's scope=yours): those you are part of, as the
    session last knew it: you are in one of their access teams or have write access to their
    root (`Decision.involved`), or GitHub has asked you to review a pull request of theirs. A
    project needs no test set up: where there is none, or you may not start one, its pull
    requests show as View only."""
    asked = reviewing(registry, listings or Listings.load(registry), login)
    return [
        p
        for p in registry.projects
        if p.key in asked or (decisions.get(p.key) is not None and decisions[p.key].involved)
    ]


@dataclass(frozen=True)
class Filters:
    """What the list is narrowed to and how it is ordered. All of it lives in the query string."""

    repo: str = ""
    mine: bool = False
    needs: bool = False
    hide_drafts: bool = False
    all_branches: bool = False  # also the pull requests into a branch the project does not follow
    sort: str = DEFAULT_SORT
    q: str = ""  # the search box: words that must each appear in the pull request's details

    @classmethod
    def from_query(cls, query) -> "Filters":
        sort = query.get("sort", "")
        return cls(
            q=" ".join(query.get("q", "").split())[:MAX_SEARCH_LENGTH],
            repo=query.get("repo", "").strip(),
            mine=query.get("mine") == "1",
            needs=query.get("needs") == "1",
            hide_drafts=query.get("hide_drafts") == "1",
            all_branches=query.get("branches") == "all",
            sort=sort if sort in SORTS else DEFAULT_SORT,
        )

    @property
    def active(self) -> bool:
        """Whether anything narrows the list (the order does not)."""
        return bool(
            self.q or self.repo or self.mine or self.needs or self.hide_drafts or self.all_branches
        )

    def keeps(self, pr: PullRequest, login: str) -> bool:
        """The filters that look at the pull request alone; "needs a test" is decided on the row."""
        if self.hide_drafts and pr.draft:
            return False
        if self.mine and pr.author_login.lower() != login.lower():
            return False
        return matches_search(pr, self.q)


@dataclass(frozen=True)
class Cell:
    """What one project says about a pull request: what the person can do there."""

    project: Project
    action: Action
    url: str  # the pull request page as seen from this project


@dataclass(frozen=True)
class Row:
    pr: PullRequest
    cells: tuple[Cell, ...]
    updated: str
    needs: bool = False  # set by `with_needs`
    fork: bool = False  # in a fork, listed as the repository it was forked from

    @property
    def url(self) -> str:
        return self.cells[0].url if self.cells else self.pr.path

    @property
    def name_projects(self) -> bool:
        """Several projects have a test for the row, so each says which it is about."""
        return sum(1 for c in self.cells if c.project.strategies) > 1

    @property
    def has_strategy(self) -> bool:
        return any(c.project.strategies for c in self.cells)

    @property
    def checks_class(self) -> str:
        """The `ci-` class of the checks word; "" when there is nothing current to say."""
        pr = self.pr
        if not pr.facts_current or not pr.checks_state:
            return ""
        return "running" if pr.checks_state == "pending" else pr.checks_state

    @property
    def checks_text(self) -> str:
        pr = self.pr
        if not self.checks_class:
            return ""
        if pr.checks_state == "failure":
            return f"{pr.checks_failed} failed" if pr.checks_failed else "Checks failed"
        if pr.checks_state == "pending":
            if pr.checks_running and (pr.checks_passed or pr.checks_failed):
                return f"{pr.checks_running} running"
            return "Checks running"
        return "Checks passed"

    @property
    def reviews(self) -> Reviews | None:
        """The Reviews cell: GitHub's decision and who took part."""
        return for_row(self.pr)


def page_url(pr: PullRequest, project_key: str) -> str:
    return f"{pr.path}?{urlencode({'project': project_key})}"


def open_pulls(repos: list[str]) -> dict[str, list[PullRequest]]:
    """The open pull requests of each repository (key: the name asked for, lower-cased; any name
    the repository has had finds it), newest first."""
    rows = repositories.named_many(repos)
    found: dict[int, list[PullRequest]] = {}
    queryset = (
        PullRequest.objects.filter(repository__in={row.pk for row in rows.values()}, state="open")
        .select_related("repository")
        .order_by("-updated_at", "-number")
    )
    for pr in queryset:
        found.setdefault(pr.repository_id, []).append(pr)
    return {key: found[row.pk] for key, row in rows.items() if row.pk in found}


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
    fork = any(is_through_ancestor(m, pr.repo) for m in members)
    return Row(pr, tuple(cells), text.ago(pr.updated_at), fork=fork)


def with_needs(rows: Iterable[Row]) -> list[Row]:
    """The rows, each marked when it needs a test: a project it belongs to has a strategy, it is
    open and not a draft, and no test was started at its head commit. A test that could not
    start, or was cancelled, does not count as started. One query answers for every row."""
    rows = list(rows)
    candidates = [r for r in rows if r.pr.is_open and not r.pr.draft and r.has_strategy]
    started = set(
        TestRun.objects.filter(pull_id__in={r.pr.pk for r in candidates})
        .exclude(state=START_FAILED)
        .exclude(conclusion="cancelled")
        .values_list("pull_id", "head_sha_at_request")
    )
    needing = {r.pr.pk for r in candidates if (r.pr.pk, r.pr.head_sha) not in started}
    return [replace(r, needs=r.pr.pk in needing) for r in rows]


def repos_of(project: Project, listings: Listings) -> list[RepoEntry]:
    """The project's repositories, each by its name now (the config may name one by a name it had
    before a rename)."""
    entries: dict[str, RepoEntry] = {}
    found = project_repos(
        project,
        listings.discovered.get(project.key, ()),
        listings.branches.get(project.key, {}),
    )
    for entry in found:
        name = listings.current(entry.repo)
        entries.setdefault(name.lower(), replace(entry, repo=name))
    return sorted(entries.values(), key=lambda e: (e.role != "root", e.repo.lower()))


# Project key -> the repositories (names now, lower-cased) a page shows of that project, for a
# page that shows only some; a project not in it shows every repository it has.
Only = Mapping[str, frozenset[str]]


def _entries(project: Project, listings: Listings, only: Only | None) -> list[RepoEntry]:
    entries = repos_of(project, listings)
    if only is None or project.key not in only:
        return entries
    return [e for e in entries if e.repo.lower() in only[project.key]]


def with_repos(
    projects: list[Project], listings: Listings, repos: Iterable[str]
) -> tuple[list[Project], dict[str, frozenset[str]]]:
    """A group's projects: those it takes whole (`projects`), then every other project that lists
    one of `repos` (by any name the repository has had), narrowed to those repositories. In the
    config's order."""
    wanted = {listings.current(name).lower() for name in repos}
    whole = {p.key for p in projects}
    only: dict[str, frozenset[str]] = {}
    for project in listings.registry.projects:
        if project.key in whole or not wanted:
            continue
        hits = frozenset(
            e.repo.lower() for e in repos_of(project, listings) if e.repo.lower() in wanted
        )
        if hits:
            only[project.key] = hits
    kept = [p for p in listings.registry.projects if p.key in whole or p.key in only]
    return kept, only


def _chosen(filters: Filters, listings: Listings) -> str:
    """The repository the list is narrowed to, by its name now, lower-cased ("" for none)."""
    return listings.current(filters.repo).lower() if filters.repo else ""


def shown_repos(
    projects: list[Project], listings: Listings, filters: Filters, only: Only | None = None
) -> list[str]:
    """The repositories the page is about to show: every one of the projects' (those `only`
    names, for a project in it), narrowed to the one chosen."""
    names: dict[str, str] = {}
    for project in projects:
        for entry in _entries(project, listings, only):
            names.setdefault(entry.repo.lower(), entry.repo)
    if filters.repo:
        return [n for key, n in names.items() if key == _chosen(filters, listings)]
    return list(names.values())


def ordered(rows: list[Row], sort: str) -> list[Row]:
    """The rows in the order asked for: by update time, and with "needs a test" first when asked
    (the update order then decides within each half)."""
    rows = sorted(rows, key=lambda r: (r.pr.updated_at, r.pr.number), reverse=sort != "oldest")
    if sort == "needs":
        rows.sort(key=lambda r: not r.needs)
    return rows


def build_rows(
    projects: list[Project],
    listings: Listings,
    filters: Filters,
    decisions: dict[str, Decision],
    login: str,
    pulls: dict[str, list[PullRequest]],
    only: Only | None = None,
) -> list[Row]:
    """One row per open pull request of the projects' repositories (those `only` names, for a
    project in it), with a cell for each project that lists it, narrowed and ordered as
    `filters` say. A project's cell is there for a pull request into a branch it follows the
    repository on, or any when `filters.all_branches`."""
    registry = listings.registry
    found: dict[int, PullRequest] = {}
    members_of: dict[int, list[Member]] = {}
    chosen = _chosen(filters, listings)
    for project in projects:
        for entry in _entries(project, listings, only):
            if chosen and entry.repo.lower() != chosen:
                continue
            members = [m for m in listings.listing(entry.repo) if m.project == project.key]
            for pr in pulls.get(entry.repo.lower(), []):
                if filters.keeps(pr, login) and (filters.all_branches or in_branches(entry, pr)):
                    found[pr.pk] = pr
                    members_of.setdefault(pr.pk, []).extend(members)
    rows = with_needs(
        make_row(pr, members_of[pk], registry, decisions, login) for pk, pr in found.items()
    )
    if filters.needs:
        rows = [r for r in rows if r.needs]
    return ordered(rows, filters.sort)
