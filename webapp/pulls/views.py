import contextlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Case, Q, When
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.views.decorators.http import require_http_methods, require_safe

from accounts import repo_access
from accounts.access import project_decisions
from github import GitHubUnavailable, NotFound, get_gateway
from hometabs.layout import ALL, EXCLUDE, MINE, ONLY, USUAL, group_id
from hometabs.store import (
    group_choices,
    layout_for,
    repo_rules,
    usual_repos,
    visible_registry,
    yours_choices,
    yours_repo_overrides,
    yours_repo_rules,
)
from hometabs.views import REPOS_NOTICE_KEY
from registry import describe, get_registry, repo_names

from . import background, listing, lookup, repositories, sync, text
from .listing import Filters, make_row
from .membership import Listings, Resolution, listings_for, resolve
from .models import PullRequest

# The one pattern a pasted link is matched against, whole. ASCII only: GitHub names are, and
# nothing else (an encoded character, a space, a query string) is let through to a request.
PULL_LINK = re.compile(
    r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)/?",
    re.ASCII,
)
MAX_LINK_LENGTH = 300
REFRESHED_KEY = "list_refreshed"  # a Refresh press within the cooldown, for the next page
UNREACHABLE = "GitHub could not be reached just now."


def _login(request: HttpRequest) -> str:
    return request.user.get_username()


def _notice(repos: list[str]) -> str:
    """The sentence for a page whose data could not all be refreshed, or ""."""
    state = sync.status(repos)
    if not state.failed:
        return ""
    if state.failed_as_of is not None:
        return f"Showing the list as of {text.clock_time(state.failed_as_of)}. {UNREACHABLE}"
    return f"{UNREACHABLE} Some pull requests may be missing."


def _updated(repos: list[str]) -> str:
    as_of = sync.status(repos).as_of
    return f"Updated {text.short_ago(as_of)}" if as_of else ""


def _refreshed(moment: datetime) -> str:
    """What the Refresh line says after a press within the cooldown: it read nothing new."""
    return f"Refreshed {text.seconds_ago(moment)}"


def _press_refresh(request: HttpRequest, repos: list[str], gateway) -> None:
    """The Refresh button of a list. When some repositories were refreshed too recently to be
    read again, the page drawn after the redirect says when (once)."""
    held = sync.press_refresh(repos, gateway=gateway)
    if held is not None:
        request.session[REFRESHED_KEY] = {"path": request.path, "at": held.timestamp()}


def _refreshed_note(request: HttpRequest) -> str:
    note = request.session.pop(REFRESHED_KEY, None)
    if not isinstance(note, dict) or note.get("path") != request.path:
        return ""
    try:
        return _refreshed(datetime.fromtimestamp(float(note["at"]), tz=UTC))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return ""


# ---------------------------------------------------------------- the lists


@require_http_methods(["GET", "HEAD", "POST"])
def pull_list(request: HttpRequest, key: str | None = None) -> HttpResponse:
    """The open pull requests of every project with a test set up (`/all/`), or of one project
    (`/p/<key>/`): one row per pull request, however many projects list its repository. A
    project with no test adds nothing to a worklist, so `/all/` leaves its rows out (its own
    page lists them). `/all/` still reads its repositories, so that search finds their pull
    requests."""
    if key is None:
        return _everything(request, ALL)
    return _project(request, key, key)


@require_http_methods(["GET", "HEAD", "POST"])
def home(request: HttpRequest) -> HttpResponse:
    """The home page (`/`): the tab the person opens first (hometabs), Your projects unless they
    chose another. The address stays `/`; the tab is marked as the current one."""
    tab = layout_for(request).default
    if tab.kind == "group" and tab.group is not None:
        return _group(request, tab.group, tab.id)
    if tab.kind == "project":
        return _project(request, tab.id, tab.id)
    if tab.id == ALL:
        return _everything(request, ALL)
    return _yours(request)


@require_http_methods(["GET", "HEAD", "POST"])
def mine(request: HttpRequest) -> HttpResponse:
    """Your projects (`/mine/`, and the home page unless the person chose another tab)."""
    return _yours(request)


@require_http_methods(["GET", "HEAD", "POST"])
def group_list(request: HttpRequest, number: int) -> HttpResponse:
    """One of the person's own groups (`/g/<number>/`): the open pull requests of the projects
    they put in it. Nobody else's groups are found here."""
    group = layout_for(request).group(number)
    if group is None:
        raise Http404("No such group.")
    return _group(request, group, group_id(number))


def _everything(request: HttpRequest, current: str) -> HttpResponse:
    projects = list(get_registry().projects)
    return _list_page(
        request,
        projects,
        tested=[p for p in projects if p.strategies],
        current=current,
        only_tested=True,
        empty="No open pull requests in the projects with a test set up.",
    )


def _project(request: HttpRequest, key: str, current: str) -> HttpResponse:
    try:
        projects = [get_registry().project(key)]
    except KeyError:
        raise Http404("No such project.") from None
    return _list_page(
        request,
        projects,
        tested=projects,
        current=current,
        only_tested=False,
        empty="No open pull requests.",
        tab=key,
    )


def _group(request: HttpRequest, group, current: str) -> HttpResponse:
    """A group lists every pull request of its projects and of the single repositories picked
    for it, as Your projects does: one with no test set up shows as View only."""
    registry = get_registry()
    projects = [p for p in registry.projects if p.key in group.projects]
    return _list_page(
        request,
        projects,
        tested=projects,
        current=current,
        only_tested=False,
        empty="No open pull requests in this group.",
        repos=group.repos,
        tab=current,
        nothing_left="This group has no projects or repositories left: edit it from the tab menu.",
    )


def _yours(request: HttpRequest) -> HttpResponse:
    """Your projects: the open pull requests of every repository of each project you are part
    of, and of nothing else: you are in one of its access teams or have write access to its root
    (as decided at sign-in and kept in the session), or GitHub has asked you to review one of its
    pull requests (listing.your_projects). The person can put any project in or leave it out
    (the menu beside the Your projects tab, hometabs.views.choose_yours)."""
    registry = get_registry()
    try:
        decisions = project_decisions(request)
    except GitHubUnavailable:
        return render(
            request,
            "pulls/list.html",
            {
                **_list_context(request, MINE),
                "notice": f"{UNREACHABLE} Your projects are not listed.",
            },
        )
    login = _login(request)
    automatic = {p.key for p in listing.your_projects(registry, decisions, login)}
    choices = yours_choices(request.user)
    yours = [p for p in registry.projects if choices.get(p.key, p.key in automatic)]
    seen = visible_registry(request).projects
    overrides = yours_repo_overrides(request.user)
    tab_rules = repo_rules(request.user)
    notice = request.session.pop(REPOS_NOTICE_KEY, None)
    menu = [
        {
            "key": p.key,
            "name": p.name,
            "choice": {True: "in", False: "out", None: "auto"}[choices.get(p.key)],
            "automatic": p.key in automatic,
            "listed": choices.get(p.key, p.key in automatic),
            "repos": _yours_repos(request, p.key, overrides.get(p.key), tab_rules.get(p.key)),
        }
        for p in seen
    ]
    if yours:
        empty = "No open pull requests in your projects."
    elif any(choices.get(p.key) is False for p in seen):
        empty = "No projects are in your projects: choose them in the menu beside the tab, above."
    else:
        empty = (
            "You are not part of any project: you have no write access to one's "
            "repository, are in none of their teams and have not been asked to review "
            "a pull request of one. You can add a project in the menu beside the tab, above."
        )
    return _list_page(
        request,
        yours,
        tested=yours,
        current=MINE,
        only_tested=False,
        empty=empty,
        per_project=True,
        extra={
            "yours_menu": menu,
            "yours_count": sum(entry["listed"] for entry in menu),
            "yours_chosen": any(entry["choice"] != "auto" for entry in menu),
            "yours_repos_chosen": any(entry["repos"]["mode"] != "tab" for entry in menu),
            "yours_notice": notice[1] if notice and notice[0] == MINE else "",
        },
    )


def _turned(request: HttpRequest) -> str:
    """The address of this list in the other direction, from its first page: what the toolbar's
    form would send, and nothing else the address came with."""
    query = QueryDict(mutable=True)
    for key in (
        "q",
        "repo",
        "assignee",
        "needs",
        "mine",
        "hide_drafts",
        "branches",
        "group",
        "sort",
    ):
        if request.GET.get(key):
            query[key] = request.GET[key]
    ascending = Filters.from_query(request.GET).ascending
    if query.get("sort") == "oldest":  # the older word for "updated, oldest first"
        query["sort"] = "updated"
    if not ascending:
        query["dir"] = "asc"
    return f"{request.path}?{query.urlencode()}" if query else request.path


def _list_context(request: HttpRequest, current: str) -> dict:
    return {
        "title": "Pull requests",
        "project_bar_current": current,
        "rows": [],
        "page": None,
        "filters": Filters.from_query(request.GET),
        "sorts": listing.SORTS,
        "groups": listing.GROUPS,
        "dir_url": _turned(request),
        "repo_options": [],
        "assignee_options": [],
        "clear_url": request.path,
    }


def _list_page(
    request: HttpRequest,
    projects: list,
    *,
    tested: list,
    current: str,
    only_tested: bool,
    empty: str,
    repos: tuple[str, ...] = (),
    nothing_left: str = "",
    tab: str = "",
    per_project: bool = False,
    extra: dict | None = None,
) -> HttpResponse:
    """A list of open pull requests over `projects` and, for a group, the single repositories
    `repos` of any other project, as the person changed them (the Repos choice of `tab`, a
    project's or group's; with `per_project`, that of each project's tab), filtered, sorted
    and cut into pages of PULLS_PAGE_SIZE rows (`?page=`, kept with the filters in the page
    links), or, grouped, all of them on one page under their headings. Where the background sync
    runs, it reads only the database."""
    gateway = get_gateway()
    registry = get_registry()
    listings = listings_for(request, registry, gateway)
    # A project the person may not see is not listed, nor counted, nor offered (repo_access)
    projects = [p for p in projects if p.key not in listings.hidden_projects]
    tested = [p for p in tested if p.key not in listings.hidden_projects]
    only = None
    if repos:
        projects, only = listing.with_repos(projects, listings, repos)
        tested = projects
    if not projects and nothing_left:
        empty = nothing_left
    usual = listing.shown_repos(projects, listings, Filters(), only) if tab else []
    if per_project:
        rules = yours_repo_rules(request.user)
    else:
        rules = repo_rules(request.user) if tab else {}
    rule = rules.get(tab)
    if per_project:
        projects, only = listing.adjusted_each(projects, listings, rules)
        tested = projects
    elif rule:
        projects, only = listing.adjusted(projects, listings, only, rule)
        tested = projects
        if not projects and rule.mode == EXCLUDE:
            empty = "Every repository of this tab is left out: change that under Repos, above."
        elif not projects:
            empty = "None of the repositories chosen for this tab is listed any more: see Repos."
    filters = Filters.from_query(request.GET)
    shown = listing.shown_repos(projects, listings, filters, only)
    if request.method == "POST":
        _press_refresh(request, shown, gateway)
        return HttpResponseRedirect(request.get_full_path())
    if not background.running():  # where a thread keeps them fresh, the page only reads
        sync.refresh(shown, gateway=gateway)

    everything = listing.shown_repos(tested, listings, Filters(), only)
    pulls = listing.open_pulls(shown)
    rows = listing.build_rows(
        projects,
        listings,
        filters,
        project_decisions(request),
        _login(request),
        pulls,
        only,
    )
    if only_tested:
        rows = [row for row in rows if row.has_strategy]
    rows = listing.grouped(rows, filters.group, projects, tested_only=only_tested)
    # A grouped list is one page: its groups fold, and the list of groups beside it names them all
    sections = listing.sections(rows) if filters.group else []
    page = (
        None
        if sections
        else Paginator(rows, settings.PULLS_PAGE_SIZE).get_page(request.GET.get("page"))
    )
    rest = request.GET.copy()
    rest.pop("page", None)
    return render(
        request,
        "pulls/list.html",
        {
            **_list_context(request, current),
            "rows": page.object_list if page else rows,
            "page": page,
            "sections": sections,
            "page_query": rest.urlencode(),
            "repo_options": sorted(everything, key=str.lower),
            "assignee_options": listing.assignee_names(pulls, filters),
            "notice": _notice(shown),
            "updated": _refreshed_note(request) or _updated(shown),
            "empty": empty,
            "repos_menu": _repos_menu(request, tab, rule, usual, everything) if tab else None,
            **(extra or {}),
        },
    )


def _choice(request: HttpRequest, rule, mode: str, usual: list) -> dict:
    """What the repository controls (hometabs/_repo_choice.html) show: `mode`, the usual
    repositories with those `rule` leaves out ticked, and every project's to choose from."""
    return {
        "mode": mode,
        "tab_summary": "",  # set in Your projects (_yours_repos)
        "usual": [
            {"name": name, "out": mode == EXCLUDE and name.lower() in rule.named}
            for name in sorted(usual, key=str.lower)
        ],
        "offered": [
            {
                "name": repo.name,
                "projects": repo.projects,
                "chosen": mode == ONLY and repo.name.lower() in rule.named,
            }
            for repo in group_choices(request).repos
        ],
    }


def _yours_repos(request: HttpRequest, key: str, rule, tab_rule) -> dict:
    """One project's repository controls in the Your projects menu: `rule` is what was chosen
    for Your projects alone (None: as the project's tab, which `tab_rule` narrows)."""
    mode = "tab" if rule is None else "default" if rule.mode == USUAL else rule.mode
    found = _choice(request, rule, mode, usual_repos(request, (key,)))
    left_out = sum(repo["out"] for repo in found["usual"])
    found["summary"] = {
        "tab": "same as its tab",
        "default": "the usual ones",
        "exclude": f"the usual ones, {left_out} left out",
        "only": f"only {sum(repo['chosen'] for repo in found['offered'])} chosen",
    }[mode]
    found["tab_summary"] = "the usual ones"
    if tab_rule:
        words = "left out" if tab_rule.mode == EXCLUDE else "chosen"
        found["tab_summary"] = f"{len(tab_rule.repos)} {words}"
    return found


def _repos_menu(request: HttpRequest, tab: str, rule, usual: list, listed: list) -> dict | None:
    """The Repos menu of a project's or group's page (hometabs/_repos.html)."""
    found = layout_for(request).tab(tab)
    if found is None:
        return None
    notice = request.session.pop(REPOS_NOTICE_KEY, None)
    mode = rule.mode if rule else "default"
    if mode == ONLY:
        count = f"{len(listed)} chosen"
    elif mode == EXCLUDE:
        count = f"{len(listed)} of {len(usual)}"
    else:
        count = str(len(usual))
    return {
        **_choice(request, rule, mode, usual),
        "tab": tab,
        "name": found.label,
        "project": found.kind == "project",
        "count": count,
        "notice": notice[1] if notice and notice[0] == tab else "",
    }


# ---------------------------------------------------------------- opening a pull request by link


@dataclass
class OpenError:
    kind: str  # invalid | unavailable | missing | unreadable | outside | forks_off
    text: str


def _outside(request: HttpRequest, resolution: Resolution, gateway) -> OpenError:
    """The refusal for a repository that belongs to no project. A fork of a project's repository
    whose project does not take forks gets its own sentence: "not a fork of one" would be false.
    Such a fork opens only when its owner may use osaid-review (lookup.shown_by_address), which
    the sentence says too: this one's owner may not, or it is private."""
    ancestor = resolution.ancestor or resolution.parent
    if resolution.fork and ancestor:
        registry = get_registry()
        for member in listings_for(request, gateway=gateway).listing(ancestor):
            project = registry.project(member.project)
            if not project.forks:
                return OpenError(
                    "forks_off",
                    f"This is {repo_names.fork_phrase(resolution.repo, resolution.parent)} of "
                    f"{resolution.parent}. Pull requests in forks of "
                    f"{project.name} are not offered for testing here, and open here only in "
                    "a public fork whose owner can use osaid-review.",
                )
    return OpenError("outside", "")


def _open_by_link(request: HttpRequest, link: str) -> HttpResponseRedirect | OpenError:
    """Open a pull request from a pasted link, or say why not. The link is matched against one
    strict pattern before anything is asked of GitHub. A fork in a project that takes no forks
    opens as its pages do (lookup.shown_by_address): when it is public and its owner may use
    osaid-review."""
    match = PULL_LINK.fullmatch(link) if len(link) <= MAX_LINK_LENGTH else None
    if match is None:
        return OpenError(
            "invalid",
            "That does not look like a pull request link. It should look like "
            "https://github.com/owner/repository/pull/123.",
        )
    owner, name, number = match.group(1), match.group(2), int(match.group(3))
    gateway = get_gateway()
    viewer = repo_access.for_request(request)
    # A repository the person may not see gets what one osaid-review cannot read gets, asked
    # before GitHub is, so the answer cannot tell the two apart
    if viewer.name_hidden(f"{owner}/{name}", check_unsaved=True):
        return OpenError("unreadable", "")
    try:
        listings = Listings.load(gateway=gateway)
        resolution = resolve(f"{owner}/{name}", listings=listings, gateway=gateway)
        if not resolution.readable or viewer.name_hidden(resolution.repo, check_unsaved=True):
            return OpenError("unreadable", "")
        resolution = lookup.shown_by_address(resolution, listings, gateway)
        if not viewer.members(resolution.members):
            return _outside(request, resolution, gateway)
        pr = repositories.saved_pull(resolution.repo, number)
        if pr is None:
            pr = sync.store_pull(gateway.get_pull(resolution.repo, number), asked=resolution.repo)
    except GitHubUnavailable:
        return OpenError("unavailable", f"{UNREACHABLE} Try again in a moment.")
    except NotFound:
        return OpenError("missing", f"That pull request was not found in {owner}/{name}.")
    return HttpResponseRedirect(pr.path)


# ---------------------------------------------------------------- search

MAX_RESULTS = 100
NUMBER = re.compile(r"#?(\d{1,9})", re.ASCII)
# repo#123 or owner/repo#123, with GitHub's characters for each name (as PULL_LINK takes them)
REPO_NUMBER = re.compile(r"(?:([\w.-]+)/)?([\w.-]+)#(\d{1,9})", re.ASCII)


def _search_rows(request: HttpRequest, pulls: list[PullRequest]) -> list[listing.Row]:
    """Rows for saved pull requests of any state. A repository that no project lists is asked
    about by its fork ancestry (answered from what is saved, mostly); one GitHub cannot be asked
    about just now gets no cells, so its rows have no Test button."""
    registry = get_registry()
    gateway = get_gateway()
    listings = Listings.load(registry, gateway)  # for resolve, which saves for everyone
    shown = listings_for(request, registry, gateway)  # what the person may see
    viewer = repo_access.for_request(request)
    decisions = project_decisions(request)
    login = _login(request)
    members: dict[str, list] = {}
    rows = []
    for pr in pulls:
        key = pr.repo.lower()
        if key not in members:
            members[key] = shown.listing(pr.repo)
            if not members[key] and not listings.listing(pr.repo):
                with contextlib.suppress(GitHubUnavailable):
                    found = resolve(pr.repo, listings=listings, gateway=gateway)
                    members[key] = list(viewer.members(found.members))
        rows.append(make_row(pr, members[key], registry, decisions, login))
    return listing.with_needs(rows)


@require_safe
def search(request: HttpRequest) -> HttpResponse:
    """The nav band's search. A pull request link opens it (or says why it cannot), and so does
    `owner/repo#123`; `#123` finds pull requests by number and `repo#123` by number in
    repositories of that name (one found is opened at once); any other words are looked for in
    the titles and authors of every pull request saved, open or closed."""
    query = request.GET.get("q", "").strip()
    if not query:
        return HttpResponseRedirect("/")
    context = {
        "title": "Search",
        "query": query,
        "rows": [],
        "error": None,
        "searched": False,
        "install_url": describe.install_url(),
    }
    by_repo = REPO_NUMBER.fullmatch(query)
    if by_repo and by_repo[1]:  # owner/repo#123: just what its link says
        query = f"https://github.com/{by_repo[1]}/{by_repo[2]}/pull/{by_repo[3]}"
    if PULL_LINK.fullmatch(query) or query.lower().startswith("http"):
        outcome = _open_by_link(request, query)
        if isinstance(outcome, HttpResponseRedirect):
            return outcome
        context["error"] = outcome
        return render(request, "pulls/search.html", context)

    number = NUMBER.fullmatch(query)
    if by_repo:
        matches = Q(number=int(by_repo[3])) & Q(repository__full_name__iendswith=f"/{by_repo[2]}")
    elif number:
        matches = Q(number=int(number[1]))
    else:
        matches = Q(title__icontains=query) | Q(author_login__icontains=query)
    found = list(
        PullRequest.objects.filter(matches)
        .exclude(repository_id__in=repo_access.for_request(request).hidden_repo_ids())
        .select_related("repository")
        .order_by(Case(When(state="open", then=0), default=1), "-updated_at", "-number")[
            : MAX_RESULTS + 1
        ]
    )
    if (by_repo or number) and len(found) == 1:
        return HttpResponseRedirect(found[0].path)
    rows = _search_rows(request, found[:MAX_RESULTS])
    context.update(
        searched=True,
        rows=rows,
        match_count=f"{MAX_RESULTS}+" if len(found) > MAX_RESULTS else str(len(found)),
    )
    return render(request, "pulls/search.html", context)
