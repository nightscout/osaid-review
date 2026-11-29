"""The rows of the pull request pages, built as plain objects for the templates: one row per
pull request however many projects list its repository, with a cell for each of those projects.
Nothing here names a project or a strategy: everything comes from the registry."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from django.db.models.functions import Lower

from accounts.access import Decision
from registry.model import Project, Registry
from runs.models import START_FAILED, TestRun

from . import text
from .access import Action, action_for
from .discovery import RepoEntry, project_repos
from .membership import Listings, Member
from .models import PullRequest

SORTS = {
    "updated": "Recently updated",
    "needs": "Needs a test first",
    "oldest": "Least recently updated",
}
DEFAULT_SORT = "updated"

# What a review decision is called, and the suffix of the `rv-` class that colours it
REVIEWS = {
    "approved": ("Approved", "approved"),
    "changes_requested": ("Changes requested", "changes"),
    "review_required": ("Review required", "requested"),
}
# Where a person's reviews leave them (github.STANCES), in words for a screen reader, and the
# suffix of the `who-` class that draws its mark
STANCE_WORDS = {
    "approved": ("approved", "approved"),
    "changes_requested": ("asked for changes", "changes"),
    "commented": ("commented", "commented"),
}
PEOPLE_SHOWN = 5  # people named under the review decision; the rest are counted


@dataclass(frozen=True)
class Filters:
    """What the list is narrowed to and how it is ordered. All of it lives in the query string."""

    repo: str = ""
    mine: bool = False
    needs: bool = False
    hide_drafts: bool = False
    sort: str = DEFAULT_SORT

    @classmethod
    def from_query(cls, query) -> "Filters":
        sort = query.get("sort", "")
        return cls(
            repo=query.get("repo", "").strip(),
            mine=query.get("mine") == "1",
            needs=query.get("needs") == "1",
            hide_drafts=query.get("hide_drafts") == "1",
            sort=sort if sort in SORTS else DEFAULT_SORT,
        )

    @property
    def active(self) -> bool:
        """Whether anything narrows the list (the order does not)."""
        return bool(self.repo or self.mine or self.needs or self.hide_drafts)

    def keeps(self, pr: PullRequest, login: str) -> bool:
        """The filters that look at the pull request alone; "needs a test" is decided on the row."""
        if self.hide_drafts and pr.draft:
            return False
        return not (self.mine and pr.author_login.lower() != login.lower())


@dataclass(frozen=True)
class Cell:
    """What one project says about a pull request: what the person can do there."""

    project: Project
    action: Action
    url: str  # the pull request page as seen from this project


@dataclass(frozen=True)
class Person:
    login: str
    word: str  # "approved", "asked for changes", "commented"
    css: str  # the `who-` class suffix


@dataclass(frozen=True)
class Row:
    pr: PullRequest
    cells: tuple[Cell, ...]
    updated: str
    needs: bool = False  # set by `with_needs`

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
    def people(self) -> tuple[Person, ...]:
        """Who other than the author reviewed or commented, as last read (none when the facts
        are about an older head commit, like the rest of them)."""
        if not self.pr.facts_current:
            return ()
        found = []
        for entry in self.pr.people or ():
            if not (isinstance(entry, list) and len(entry) == 2):
                continue
            login, stance = entry
            if isinstance(login, str) and login and stance in STANCE_WORDS:
                found.append(Person(login, *STANCE_WORDS[stance]))
        return tuple(found)

    @property
    def people_shown(self) -> tuple[Person, ...]:
        return self.people[:PEOPLE_SHOWN]

    @property
    def people_more(self) -> int:
        return max(0, len(self.people) - PEOPLE_SHOWN)

    @property
    def review(self) -> tuple[str, str]:
        """(words, `rv-` class suffix) of the review decision: "No review" when there is none."""
        decision = self.pr.review_decision if self.pr.facts_current else ""
        return REVIEWS.get(decision, ("No review", "none"))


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
) -> list[Row]:
    """One row per open pull request of the projects' repositories, with a cell for each project
    that lists it, narrowed and ordered as `filters` say."""
    registry = listings.registry
    found: dict[int, PullRequest] = {}
    members_of: dict[int, list[Member]] = {}
    for project in projects:
        for entry in repos_of(project, listings):
            if filters.repo and entry.repo.lower() != filters.repo.lower():
                continue
            members = [m for m in listings.listing(entry.repo) if m.project == project.key]
            for pr in pulls.get(entry.repo.lower(), []):
                if filters.keeps(pr, login):
                    found[pr.pk] = pr
                    members_of.setdefault(pr.pk, []).extend(members)
    rows = with_needs(
        make_row(pr, members_of[pk], registry, decisions, login) for pk, pr in found.items()
    )
    if filters.needs:
        rows = [r for r in rows if r.needs]
    return ordered(rows, filters.sort)
