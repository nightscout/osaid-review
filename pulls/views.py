import contextlib
import re
from dataclasses import asdict, dataclass

from django.conf import settings
from django.db.models import Case, Q, When
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_http_methods, require_safe

from accounts.access import project_decisions, user_token
from github import GitHubUnavailable, NotFound, RepoInfo, get_gateway
from registry import describe, get_registry
from runs import rerun
from runs.pageforms import Bound, OptionForm, option_forms

from . import clock, listing, lookup, picker, sync, text
from .listing import Filters, make_row
from .membership import Listings, Resolution, resolve
from .models import PullRequest

# The one pattern a pasted link is matched against, whole. ASCII only: GitHub names are, and
# nothing else (an encoded character, a space, a query string) is let through to a request.
PULL_LINK = re.compile(
    r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)/?",
    re.ASCII,
)
MAX_LINK_LENGTH = 300
FORKS_KEY = "mine_forks"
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
    return f"Updated {text.ago(as_of)}" if as_of else ""


# ---------------------------------------------------------------- the lists


@require_http_methods(["GET", "HEAD", "POST"])
def pull_list(request: HttpRequest, key: str | None = None) -> HttpResponse:
    """Every project's open pull requests (`/`), or one project's (`/p/<key>/`): one row per
    pull request, however many projects list its repository."""
    registry = get_registry()
    if key is None:
        projects = list(registry.projects)
    else:
        try:
            projects = [registry.project(key)]
        except KeyError:
            raise Http404("No such project.") from None
    gateway = get_gateway()
    listings = Listings.load(registry, gateway)
    filters = Filters.from_query(request.GET)
    repos = listing.shown_repos(projects, listings, filters)
    sync.refresh(repos, force=request.method == "POST", gateway=gateway)
    if request.method == "POST":
        return HttpResponseRedirect(request.get_full_path())

    everything = listing.shown_repos(projects, listings, Filters())
    rows = listing.build_rows(
        projects,
        listings,
        filters,
        project_decisions(request),
        _login(request),
        listing.open_pulls(repos),
    )
    shown, unset = rows, []
    if key is None:
        # Projects with no test set up yet add nothing to a worklist: they are folded away
        shown = [r for r in rows if r.has_strategy]
        unset = [r for r in rows if not r.has_strategy]
    return render(
        request,
        "pulls/list.html",
        {
            "title": "Pull requests",
            "project_bar_current": key or "all",
            "rows": shown,
            "unset": unset,
            "unset_names": ", ".join(sorted({c.project.name for r in unset for c in r.cells})),
            "filters": filters,
            "sorts": listing.SORTS,
            "repo_options": sorted(everything, key=str.lower),
            "notice": _notice(repos),
            "updated": _updated(repos),
            "clear_url": request.path,
        },
    )


# ---------------------------------------------------------------- one pull request


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


def render_pull(
    request: HttpRequest,
    pr: PullRequest,
    resolution: Resolution,
    *,
    context_project: str = "",
    selected: str | None = None,
    bound: Bound | None = None,
    error: str = "",
    rerun_note: str = "",
    status: int = 200,
) -> HttpResponse:
    """The page of a pull request: its facts, the strategy picker with a form for each option,
    and its earlier tests. `bound` redraws one option's form with what the person sent, and
    `error` says why a start was refused."""
    registry = get_registry()
    context = context_project if context_project in resolution.project_keys else None
    chosen = None
    forms: list[OptionForm] = []
    if pr.is_open:
        chosen = picker.build(
            registry,
            resolution,
            project_decisions(request),
            _login(request),
            context,
            selected,
        )
        forms = option_forms(request.user, registry, chosen, resolution, bound)
    # MOCK-UP (local only, ?v=2): the proposed PR page with invented timeline and checks
    template = "pulls/pull.html"
    if settings.LOCAL_MODE and request.GET.get("v") == "2":
        tab = request.GET.get("tab", "")
        if tab == "commits" and request.GET.get("sha"):
            tab = "commit"
        template = (
            f"pulls/pull_v2_{tab}_mockup.html"
            if tab in ("testing", "commits", "commit", "checks", "files")
            else "pulls/pull_v2_mockup.html"
        )
    return render(
        request,
        template,
        {
            "title": pr.title,
            "pr": pr,
            "resolution": resolution,
            "projects": [registry.project(k).name for k in resolution.project_keys],
            "picker": chosen,
            "forms": forms,
            "error": error,
            "rerun_note": rerun_note,
            "context_project": context or "",
            "back_url": f"/p/{context}/" if context else "/",
        },
        status=status,
    )


@require_safe
def pull_page(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """A pull request in any repository that belongs to a project, forks included."""
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway())
    except GitHubUnavailable:
        return _unavailable(request)
    selected = request.GET.get("strategy", "")
    bound, note = None, ""
    if request.GET.get("rerun", "").isdecimal():
        selected, bound, note = rerun.fill(pr, int(request.GET["rerun"]), selected)
    return render_pull(
        request,
        pr,
        resolution,
        context_project=request.GET.get("project", ""),
        selected=selected,
        bound=bound,
        rerun_note=note,
    )


# ---------------------------------------------------------------- your repositories


@dataclass
class OpenError:
    kind: str  # invalid | unavailable | missing | unreadable | outside | forks_off
    text: str


def _outside(resolution: Resolution, gateway) -> OpenError:
    """The refusal for a repository that belongs to no project. A fork of a project's repository
    whose project does not take forks gets its own sentence: "not a fork of one" would be false."""
    if resolution.fork and resolution.parent:
        registry = get_registry()
        for member in Listings.load(gateway=gateway).listing(resolution.parent):
            project = registry.project(member.project)
            if not project.forks:
                return OpenError(
                    "forks_off",
                    f"This is a fork of {resolution.parent}. Pull requests in forks of "
                    f"{project.name} are not offered for testing here.",
                )
    return OpenError("outside", "")


def _open_by_link(request: HttpRequest, link: str) -> HttpResponseRedirect | OpenError:
    """Open a pull request from a pasted link, or say why not. The link is matched against one
    strict pattern before anything is asked of GitHub."""
    match = PULL_LINK.fullmatch(link) if len(link) <= MAX_LINK_LENGTH else None
    if match is None:
        return OpenError(
            "invalid",
            "That does not look like a pull request link. It should look like "
            "https://github.com/owner/repository/pull/123.",
        )
    owner, name, number = match.group(1), match.group(2), int(match.group(3))
    gateway = get_gateway()
    try:
        resolution = resolve(f"{owner}/{name}", gateway=gateway)
        if not resolution.readable:
            return OpenError("unreadable", "")
        if not resolution.members:
            return _outside(resolution, gateway)
        pr = PullRequest.objects.filter(repo__iexact=resolution.repo, number=number).first()
        if pr is None:
            pr = sync.store_pull(gateway.get_pull(resolution.repo, number))
    except GitHubUnavailable:
        return OpenError("unavailable", f"{UNREACHABLE} Try again in a moment.")
    except NotFound:
        return OpenError("missing", f"That pull request was not found in {owner}/{name}.")
    return HttpResponseRedirect(pr.path)


@dataclass(frozen=True)
class Fork:
    """One of the person's forks that belongs to a project, as a chip above the list."""

    repo: str
    parent: str
    readable: bool  # False: private, and osaid-review is not installed on it


def _cached_forks(request: HttpRequest, force: bool) -> list[RepoInfo] | None:
    session = request.session
    stored = session.get(FORKS_KEY)
    if force or not isinstance(stored, dict) or stored.get("login") != _login(request):
        return None
    if (
        not 0
        <= clock.now().timestamp() - float(stored.get("at", 0))
        < (settings.PULLS_FORKS_SESSION_SECONDS)
    ):
        return None
    try:
        return [RepoInfo(**row) for row in stored["forks"]]
    except (KeyError, TypeError):
        return None


def _own_forks(request: HttpRequest, gateway, force: bool) -> list[RepoInfo]:
    """The person's own forks, from GitHub or from the session (kept for ten minutes). Raises
    GitHubUnavailable."""
    cached = _cached_forks(request, force)
    if cached is not None:
        return cached
    forks = gateway.user_forks(_login(request), user_token(request))
    request.session[FORKS_KEY] = {
        "login": _login(request),
        "at": clock.now().timestamp(),
        "forks": [asdict(f) for f in forks],
    }
    return forks


def _forks(request: HttpRequest, gateway, force: bool) -> dict:
    """The person's forks that belong to a project, and their open pull requests as one list."""
    registry = get_registry()
    decisions = project_decisions(request)
    login = _login(request)
    listings = Listings.load(registry, gateway)
    infos = sorted(_own_forks(request, gateway, force), key=lambda f: f.full_name.lower())
    resolved = [
        (info, resolve(info.full_name, known=info, listings=listings, gateway=gateway))
        for info in infos
    ]
    inside = [res for _, res in resolved if res.members]
    readable = [res.repo for res in inside if res.readable]
    sync.refresh(readable, force=force, gateway=gateway)
    pulls = listing.open_pulls(readable)
    rows = []
    for res in inside:
        if res.readable:
            members = list(res.members)
            rows += [
                make_row(pr, members, registry, decisions, login)
                for pr in pulls.get(res.repo.lower(), [])
            ]
    rows = listing.ordered(listing.with_needs(rows), listing.DEFAULT_SORT)
    reasons = dict.fromkeys(
        cell.action.reason for row in rows for cell in row.cells if cell.action.kind == "view_only"
    )
    return {
        "forks": [Fork(res.repo, res.parent, res.readable) for res in inside],
        "rows": rows,
        "reasons": list(reasons),
        "notice": _notice(readable),
    }


@require_http_methods(["GET", "HEAD", "POST"])
def mine(request: HttpRequest) -> HttpResponse:
    """The pull requests in the person's own forks that belong to a project."""
    context = {
        "title": "Your repositories",
        "project_bar_current": "mine",
        "install_url": describe.install_url(),
    }
    try:
        context.update(_forks(request, get_gateway(), request.method == "POST"))
    except GitHubUnavailable:
        context["forks_unavailable"] = f"{UNREACHABLE} Your repositories are not listed."
    return render(request, "pulls/mine.html", context)


# ---------------------------------------------------------------- search

MAX_RESULTS = 100
NUMBER = re.compile(r"#?(\d{1,9})", re.ASCII)


def _search_rows(request: HttpRequest, pulls: list[PullRequest]) -> list[listing.Row]:
    """Rows for saved pull requests of any state. A repository that no project lists is asked
    about by its fork ancestry (answered from what is saved, mostly); one GitHub cannot be asked
    about just now gets no cells, so its rows have no Test button."""
    registry = get_registry()
    gateway = get_gateway()
    listings = Listings.load(registry, gateway)
    decisions = project_decisions(request)
    login = _login(request)
    members: dict[str, list] = {}
    rows = []
    for pr in pulls:
        key = pr.repo.lower()
        if key not in members:
            members[key] = listings.listing(pr.repo)
            if not members[key]:
                with contextlib.suppress(GitHubUnavailable):
                    found = resolve(pr.repo, listings=listings, gateway=gateway)
                    members[key] = list(found.members)
        rows.append(make_row(pr, members[key], registry, decisions, login))
    return listing.with_needs(rows)


@require_safe
def search(request: HttpRequest) -> HttpResponse:
    """The nav band's search. A pull request link opens it (or says why it cannot), `#123` finds
    pull requests by number (one is opened at once), and any other words are looked for in the
    titles and authors of every pull request saved, open or closed."""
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
    if PULL_LINK.fullmatch(query) or query.lower().startswith("http"):
        outcome = _open_by_link(request, query)
        if isinstance(outcome, HttpResponseRedirect):
            return outcome
        context["error"] = outcome
        return render(request, "pulls/search.html", context)

    number = NUMBER.fullmatch(query)
    if number:
        matches = Q(number=int(number[1]))
    else:
        matches = Q(title__icontains=query) | Q(author_login__icontains=query)
    found = list(
        PullRequest.objects.filter(matches).order_by(
            Case(When(state="open", then=0), default=1), "-updated_at", "-number"
        )[: MAX_RESULTS + 1]
    )
    if number and len(found) == 1:
        return HttpResponseRedirect(found[0].path)
    context.update(
        searched=True,
        rows=_search_rows(request, found[:MAX_RESULTS]),
        match_count=f"{MAX_RESULTS}+" if len(found) > MAX_RESULTS else str(len(found)),
    )
    return render(request, "pulls/search.html", context)
