"""The rows of the pull request pages, built as plain objects for the templates: one row per
pull request however many projects list its repository, with a cell for each of those projects.
Nothing here names a project or a strategy: everything comes from the registry."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from django.utils.text import slugify

from accounts.access import Decision
from hometabs.layout import EXCLUDE, USUAL, RepoRule
from osaid_review import timing
from registry.model import Project, Registry
from runs.models import START_FAILED, TestRun

from . import repositories, text
from .access import Action, action_for
from .discovery import RepoEntry, project_repos
from .membership import Listings, Member, is_through_ancestor
from .models import PullRequest
from .reviews import DECISIONS, NO_REVIEW, ROW_PEOPLE, Reviews, for_row

# What the list is ordered by; `dir=asc` turns the order round (newest first without it)
SORTS = {
    "updated": "Updated date",
    "created": "Created date",
    "needs": "Needs a test first",
}
DEFAULT_SORT = "updated"
# What the rows can be put under headings by ("" for no headings)
GROUPS = {
    "project": "Project",
    "repo": "Repository",
    "assignee": "Assignee",
    "author": "Author",
    "status": "Status",
}
# How many rows of a group a grouped list shows before its "Show all" (the rest are folded)
GROUP_SHOWN = 10
# The headings of a list grouped by status, in the order they come
STATUSES = (*(words for words, _ in DECISIONS.values()), NO_REVIEW[0])
# The heading of the pull requests assigned to nobody, last in a list grouped by assignee
UNASSIGNED = "Not assigned"
# `assignee=` takes a login or one of these, which no login can be
ASSIGNED_TO_ME = "@me"
ASSIGNED_TO_NOBODY = "@none"
MAX_SEARCH_LENGTH = 200
MAX_LOGIN_LENGTH = 100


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


def assigned(assignees: list[str], wanted: str, login: str) -> bool:
    """Whether a pull request assigned to `assignees` is what `assignee=` asked for: a login,
    ASSIGNED_TO_ME (`login`) or ASSIGNED_TO_NOBODY."""
    if wanted == ASSIGNED_TO_NOBODY:
        return not assignees
    wanted = login if wanted == ASSIGNED_TO_ME else wanted
    return wanted.lower() in (name.lower() for name in assignees)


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
    choices: Mapping[str, bool] | None = None,
) -> list[Project]:
    """Your projects (the home page, and the API's scope=yours): those you are part of, as the
    session last knew it: you are in one of their access teams or have write access to their
    root (`Decision.involved`), or GitHub has asked you to review a pull request of theirs. A
    project needs no test set up: where there is none, or you may not start one, its pull
    requests show as View only.

    `choices` is the person's own say (hometabs.store.yours_choices): a project mapped to True is
    in the list and one mapped to False is not, whatever the above; one not named is as above.
    It changes what is listed, never what they may see or start. None: no say, the rule alone."""
    choices = choices or {}
    asked = reviewing(registry, listings or Listings.load(registry), login)
    return [
        p
        for p in registry.projects
        if choices.get(
            p.key,
            p.key in asked or (decisions.get(p.key) is not None and decisions[p.key].involved),
        )
    ]


@dataclass(frozen=True)
class Filters:
    """What the list is narrowed to and how it is ordered. All of it lives in the query string."""

    repo: str = ""
    assignee: str = ""  # a login, ASSIGNED_TO_ME or ASSIGNED_TO_NOBODY
    mine: bool = False
    needs: bool = False
    hide_drafts: bool = False
    all_branches: bool = False  # also the pull requests into a branch the project does not follow
    sort: str = DEFAULT_SORT
    ascending: bool = False  # oldest first
    group: str = ""  # a key of GROUPS, or "" for no headings
    q: str = ""  # the search box: words that must each appear in the pull request's details

    @classmethod
    def from_query(cls, query) -> "Filters":
        sort = query.get("sort", "")
        ascending = query.get("dir") == "asc"
        if sort == "oldest":  # what "updated, oldest first" was called in older links
            sort, ascending = "updated", True
        group = query.get("group", "")
        return cls(
            ascending=ascending,
            group=group if group in GROUPS else "",
            q=" ".join(query.get("q", "").split())[:MAX_SEARCH_LENGTH],
            repo=query.get("repo", "").strip(),
            assignee=query.get("assignee", "").strip()[:MAX_LOGIN_LENGTH],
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
            self.q
            or self.repo
            or self.assignee
            or self.mine
            or self.needs
            or self.hide_drafts
            or self.all_branches
        )

    @property
    def checked(self) -> int:
        """How many boxes of the Filter menu are ticked."""
        return sum((self.needs, self.mine, self.hide_drafts, self.all_branches))

    def keeps(self, pr: PullRequest, login: str) -> bool:
        """The filters that look at the pull request alone; "needs a test" is decided on the row."""
        if self.hide_drafts and pr.draft:
            return False
        if self.mine and pr.author_login.lower() != login.lower():
            return False
        if self.assignee and not assigned(pr.assignees, self.assignee, login):
            return False
        return matches_search(pr, self.q)


@dataclass(frozen=True)
class Cell:
    """What one project says about a pull request: what the person can do there."""

    project: Project
    action: Action
    url: str  # the pull request page as seen from this project


@dataclass(frozen=True)
class AssigneeLine:
    """Who a list row says the pull request is assigned to."""

    names: tuple[str, ...]  # none: assigned to nobody
    hidden: tuple[str, ...] = ()  # assignees counted, not named

    @property
    def more(self) -> int:
        return len(self.hidden)

    @property
    def several(self) -> bool:
        return len(self.names) + self.more > 1


@dataclass(frozen=True)
class Row:
    pr: PullRequest
    cells: tuple[Cell, ...]
    updated: str
    needs: bool = False  # set by `with_needs`
    fork: bool = False  # in a fork, listed as the repository it was forked from
    group: str = ""  # the heading it is under, in a grouped list (set by `grouped`)
    group_size: int = 0  # how many rows are under that heading
    viewer: str = ""  # the login of the person the list is for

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
    def assigned(self) -> AssigneeLine:
        """The assignees a row names, the viewer first."""
        me = self.viewer.lower()
        names = sorted(self.pr.assignees, key=lambda name: name.lower() != me)
        return AssigneeLine(tuple(names[:ROW_PEOPLE]), tuple(names[ROW_PEOPLE:]))

    @property
    def assignee_line(self) -> AssigneeLine | None:
        """The bold first line of the row's Reviews cell. None when there is nothing to
        say: it is closed, or approved (who is assigned no longer matters; only an approval
        known to stand at the head commit counts), or the assignees are not known."""
        pr = self.pr
        if not pr.is_open or (pr.facts_current and pr.review_decision == "approved"):
            return None
        # A repository with no ETag has not been listed whole since assignees were first saved
        # (migration 0015 forgot them all), so an empty list there may only be a missing one
        if not pr.assignees and not pr.repository.etag:
            return None
        return self.assigned

    @property
    def reviews(self) -> Reviews | None:
        """The Reviews cell: GitHub's decision and who took part."""
        return for_row(self.pr)


def page_url(pr: PullRequest, project_key: str) -> str:
    return f"{pr.path}?{urlencode({'project': project_key})}"


@timing.timed("open_pulls")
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


def assignee_names(pulls: Mapping[str, list[PullRequest]], filters: Filters) -> list[str]:
    """The people the Assignee menu offers: everyone one of `pulls` is assigned to, and the one
    the list is narrowed to, by name."""
    names = {name.lower(): name for prs in pulls.values() for pr in prs for name in pr.assignees}
    chosen = filters.assignee
    if chosen and not chosen.startswith("@"):
        names.setdefault(chosen.lower(), chosen)
    return [names[key] for key in sorted(names)]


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
    return Row(pr, tuple(cells), text.ago(pr.updated_at), fork=fork, viewer=login)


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
    if project.key in listings.hidden_projects:
        return []
    found = project_repos(
        project,
        listings.discovered.get(project.key, ()),
        listings.branches.get(project.key, {}),
    )
    for entry in found:
        name = listings.current(entry.repo)
        if listings.hides(name):
            continue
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
    kept = [
        p
        for p in listings.registry.projects
        if (p.key in whole or p.key in only) and p.key not in listings.hidden_projects
    ]
    return kept, only


def _repo_sets(
    projects: list[Project], listings: Listings, only: Only | None, rule: RepoRule | None
) -> dict[str, set[str]]:
    """Project key -> the repositories (lower-cased) a tab of `projects` shows of it, once the
    person's `rule` for that tab has had its say."""
    own = {p.key: {e.repo.lower() for e in _entries(p, listings, only)} for p in projects}
    if rule is None or rule.mode == USUAL:
        return own
    named = {listings.current(name).lower() for name in rule.repos}
    if rule.mode == EXCLUDE:
        return {key: repos - named for key, repos in own.items()}
    everyone = {
        p.key: {e.repo.lower() for e in repos_of(p, listings)} for p in listings.registry.projects
    }
    found: dict[str, set[str]] = {}
    for repo in named:
        # the tab's own projects that list it; else every project that does
        listers = [key for key, repos in everyone.items() if repo in repos]
        for key in [key for key in listers if key in own] or listers:
            found.setdefault(key, set()).add(repo)
    return found


def _narrowed(
    found: dict[str, set[str]], listings: Listings
) -> tuple[list[Project], dict[str, frozenset[str]]]:
    kept = [p for p in listings.registry.projects if found.get(p.key)]
    return kept, {p.key: frozenset(found[p.key]) for p in kept}


def adjusted(
    projects: list[Project], listings: Listings, only: Only | None, rule: RepoRule | None
) -> tuple[list[Project], Only | None]:
    """A tab's projects (and which of their repositories, `only`) as the person changed them:
    `rule` leaves some out, or names the only ones there are (hometabs.layout.RepoRule)."""
    if rule is None:
        return projects, only
    return _narrowed(_repo_sets(projects, listings, only, rule), listings)


def adjusted_each(
    projects: list[Project], listings: Listings, rules: Mapping[str, RepoRule]
) -> tuple[list[Project], Only | None]:
    """Your projects: each project lists what its own tab does (`rules`, by project key)."""
    if not any(p.key in rules for p in projects):
        return projects, None
    found: dict[str, set[str]] = {}
    for project in projects:
        for key, repos in _repo_sets([project], listings, None, rules.get(project.key)).items():
            found.setdefault(key, set()).update(repos)
    return _narrowed(found, listings)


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


def ordered(rows: list[Row], sort: str, ascending: bool = False) -> list[Row]:
    """The rows in the order asked for: by when each was opened ("created") or last updated,
    newest first unless `ascending`; with "needs a test" first when asked (the update order then
    decides within each half). A pull request saved before its opening time was kept goes by its
    update time until its list is next read."""

    def moment(row: Row):
        pr = row.pr
        when = pr.created_at if sort == "created" and pr.created_at else pr.updated_at
        return (when, pr.number)

    rows = sorted(rows, key=moment, reverse=not ascending)
    if sort == "needs":
        rows.sort(key=lambda r: not r.needs)
    return rows


def _status(row: Row) -> str:
    """The row's heading in a list grouped by status: what its Reviews cell says, "No review"
    when that cell is empty."""
    reviews = row.reviews
    return reviews.decision if reviews else NO_REVIEW[0]


def _people(row: Row, group: str) -> list[str]:
    """The headings a row comes under in a list grouped by "author" or "assignee"."""
    if group == "author":
        return [row.pr.author_login]
    return row.pr.assignees or [UNASSIGNED]


def _under(rows: Iterable[Row], heading: str) -> list[Row]:
    rows = list(rows)
    return [replace(row, group=heading, group_size=len(rows)) for row in rows]


def grouped(
    rows: list[Row], group: str, projects: list[Project], *, tested_only: bool = False
) -> list[Row]:
    """The rows put under headings, each knowing its heading and how many rows share it; within a
    heading they keep the order they came in. With no `group`, the rows as they are.

    "status": GitHub's review decision, in the order of STATUSES. "repo": the repository, by
    name. "author" and "assignee": the person, by name; a pull request assigned to several is
    under each, and those assigned to nobody come last. "project": the page's projects in their
    order (those with a test, when `tested_only`); a pull request of a repository several of them
    list is under each, and each of those rows is about that project alone (its page for the pull
    request, its test)."""
    if group == "status":
        return [
            row
            for status in STATUSES
            for row in _under((r for r in rows if _status(r) == status), status)
        ]
    if group == "repo":
        names = sorted({row.pr.repo for row in rows}, key=str.lower)
        return [
            row for name in names for row in _under((r for r in rows if r.pr.repo == name), name)
        ]
    if group in ("author", "assignee"):
        people = {name for row in rows for name in _people(row, group)}
        return [
            row
            for name in sorted(people, key=lambda name: (name == UNASSIGNED, name.lower()))
            for row in _under((r for r in rows if name in _people(r, group)), name)
        ]
    if group == "project":
        found: list[Row] = []
        for project in projects:
            if tested_only and not project.strategies:
                continue
            found += _under(
                (
                    replace(row, cells=(cell,))
                    for row in rows
                    for cell in row.cells
                    if cell.project.key == project.key
                ),
                project.name,
            )
        return found
    return rows


@dataclass(frozen=True)
class Section:
    """One heading of a grouped list and the rows under it. `anchor` is its id on the page, for
    the list of groups beside it and for links."""

    heading: str
    anchor: str
    rows: tuple[Row, ...]

    @property
    def shown(self) -> tuple[Row, ...]:
        return self.rows[:GROUP_SHOWN]

    @property
    def rest(self) -> tuple[Row, ...]:
        return self.rows[GROUP_SHOWN:]


def sections(rows: list[Row]) -> list[Section]:
    """The rows of a grouped list (`grouped`) as its headings in order, each with its rows and a
    page id made from the heading ("group-changes-requested"), told apart by a number where two
    headings make the same one."""
    found: list[Section] = []
    taken: set[str] = set()
    for row in rows:
        if found and found[-1].heading == row.group:
            found[-1] = replace(found[-1], rows=(*found[-1].rows, row))
            continue
        base = f"group-{slugify(row.group) or 'other'}"
        anchor, n = base, 2
        while anchor in taken:
            anchor, n = f"{base}-{n}", n + 1
        taken.add(anchor)
        found.append(Section(row.group, anchor, (row,)))
    return found


@timing.timed("pull_rows")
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
    return ordered(rows, filters.sort, filters.ascending)
