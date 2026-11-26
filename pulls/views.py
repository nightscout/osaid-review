import re
from dataclasses import asdict, dataclass, field

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_http_methods, require_safe

from accounts.access import project_decisions, user_token
from github import GitHubUnavailable, NotFound, RepoInfo, get_gateway
from registry import describe, get_registry
from runs import rerun
from runs.pageforms import Bound, OptionForm, option_forms

from . import clock, listing, lookup, picker, sync, text
from .listing import Block, Filters, make_row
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
    """Every project's open pull requests (`/`), or one project's (`/p/<key>/`)."""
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

    decisions = project_decisions(request)
    login = _login(request)
    everything = listing.shown_repos(projects, listings, Filters())
    pulls = listing.open_pulls(repos)
    groups = listing.build_groups(projects, listings, filters, decisions, login, pulls)
    if settings.LOCAL_MODE and request.GET.get("v") == "2":
        return _mock_v2_list(request, groups, login, key, sorted(everything, key=str.lower))
    return render(
        request,
        "pulls/list.html",
        {
            "title": "Pull requests",
            "project_bar_current": key or "all",
            "groups": groups,
            "filters": filters,
            "repo_options": sorted(everything, key=str.lower),
            "author_options": listing.authors(pulls, login),
            "notice": _notice(repos),
            "updated": _updated(repos),
            "no_match": filters.active and not any(g.blocks for g in groups),
            "clear_url": request.path,
        },
    )


# ---------------------------------------------------------------- MOCK-UP (local only, ?v=2)

# Invented facts the list does not read yet: checks, review state, comments, size.
_MOCK_FACTS = {
    9001: ("success", "Checks passed", "approved", 4, 120, 14),
    9002: ("running", "Checks running", "", 1, 64, 31),
    9003: ("failure", "2 failed", "", 0, 18, 6),
    9004: ("failure", "1 failed", "approved", 6, 52, 1),
    9005: ("success", "Checks passed", "requested", 0, 9, 9),
    9010: ("success", "Checks passed", "approved", 2, 40, 22),
    9020: ("waiting", "Awaiting approval", "", 1, 12, 3),
    12: ("success", "Checks passed", "", 0, 33, 12),
    3: ("failure", "1 failed", "", 2, 21, 4),
    7: ("running", "Checks running", "requested", 0, 15, 2),
}


# Pretend these got a push after their last test, so "Needs a test" has something to show.
_MOCK_PUSHED_SINCE = {9002}


@dataclass
class _MockRow:
    row: object
    cells: list
    needs: bool
    facts: tuple


def _mock_v2_list(request, groups, login, key, repo_options):
    """One row per pull request, worklist filters and sort, and the nav bar's search."""
    from runs.models import START_FAILED, TestRun

    query = request.GET.get("q", "").strip()
    link = PULL_LINK.fullmatch(query)
    if link:
        return HttpResponseRedirect(f"/pr/{link[1]}/{link[2]}/{link[3]}/?v=2")
    merged: dict[int, _MockRow] = {}
    for group in groups:
        for block in group.blocks:
            for row in block.rows:
                item = merged.get(row.pr.pk)
                if item is None:
                    facts = _MOCK_FACTS.get(row.pr.number)
                    merged[row.pr.pk] = _MockRow(row, list(row.cells), False, facts)
                else:
                    seen = {c.project.key for c in item.cells}
                    item.cells += [c for c in row.cells if c.project.key not in seen]
    items = list(merged.values())
    for item in items:
        pr = item.row.pr
        tested = (
            TestRun.objects.filter(pull_id=pr.pk, head_sha_at_request=pr.head_sha)
            .exclude(state=START_FAILED)
            .exclude(conclusion="cancelled")
            .exists()
        )
        tested = tested and pr.number not in _MOCK_PUSHED_SINCE
        item.needs = any(c.project.strategies for c in item.cells) and not pr.draft and not tested
    number = re.fullmatch(r"#?(\d+)", query)
    if number:
        items = [i for i in items if i.row.pr.number == int(number[1])]
        if len(items) == 1:
            return HttpResponseRedirect(f"{items[0].row.pr.path}?v=2")
    elif query:
        needle = query.lower()
        items = [
            i
            for i in items
            if needle in i.row.pr.title.lower() or needle in i.row.pr.author_login.lower()
        ]
    if request.GET.get("needs") == "1":
        items = [i for i in items if i.needs]
    if request.GET.get("mine") == "1":
        items = [i for i in items if i.row.pr.author_login.lower() == login.lower()]
    order = request.GET.get("sort", "updated")
    items.sort(key=lambda i: i.row.pr.updated_at, reverse=order != "oldest")
    if order == "needs":
        items.sort(key=lambda i: not i.needs)
    shown = [i for i in items if any(c.project.strategies for c in i.cells)]
    unset = [i for i in items if not any(c.project.strategies for c in i.cells)]
    unset_projects = sorted({c.project.name for i in unset for c in i.cells})
    return render(
        request,
        "pulls/list_v2_mockup.html",
        {
            "title": "Pull requests",
            "project_bar_current": key or "all",
            "items": shown,
            "unset": unset,
            "unset_projects": ", ".join(unset_projects),
            "match_count": len(shown) + len(unset),
            "repo_options": repo_options,
            "query": query,
            "f": request.GET,
            "updated": _updated(repo_options),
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


@dataclass
class ForkBlock:
    repo: str
    parent: str
    project_names: list[str]
    block: Block | None  # None: osaid-review cannot read it
    reasons: list[str] = field(default_factory=list)

    @property
    def open_count(self) -> int:
        return self.block.open_count if self.block else 0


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


def _fork_blocks(request: HttpRequest, gateway, force: bool) -> dict:
    """The person's forks that belong to a project, with their open pull requests."""
    registry = get_registry()
    decisions = project_decisions(request)
    login = _login(request)
    listings = Listings.load(registry, gateway)
    infos = sorted(_own_forks(request, gateway, force), key=lambda f: f.full_name.lower())
    resolved = [
        (info, resolve(info.full_name, known=info, listings=listings, gateway=gateway))
        for info in infos
    ]
    inside = [(info, res) for info, res in resolved if res.members]
    readable = [res.repo for _, res in inside if res.readable]
    sync.refresh(readable, force=force, gateway=gateway)
    pulls = listing.open_pulls(readable)
    blocks = []
    for _, res in inside:
        names = [registry.project(m.project).name for m in res.members]
        if not res.readable:
            blocks.append(ForkBlock(res.repo, res.parent, names, None))
            continue
        members = list(res.members)
        rows = [
            make_row(pr, members, registry, decisions, login)
            for pr in pulls.get(res.repo.lower(), [])
        ]
        reasons = list(
            dict.fromkeys(
                cell.action.reason
                for row in rows
                for cell in row.cells
                if cell.action.kind == "view_only"
            )
        )
        blocks.append(
            ForkBlock(res.repo, res.parent, names, Block(res.repo, rows), reasons=reasons)
        )
    return {
        "fork_blocks": blocks,
        "not_in_projects": len(resolved) - len(inside),
        "notice": _notice(readable),
    }


@require_http_methods(["GET", "HEAD", "POST"])
def mine(request: HttpRequest) -> HttpResponse:
    """Open any pull request by its link, and the person's own forks that belong to a project."""
    error = None
    link = ""
    force = False
    if request.method == "POST":
        if "link" in request.POST:
            link = request.POST["link"]
            outcome = _open_by_link(request, link)
            if isinstance(outcome, HttpResponseRedirect):
                return outcome
            error = outcome
        else:
            force = True
    context = {
        "title": "Your repositories",
        "project_bar_current": "mine",
        "error": error,
        "link": link,
        "install_url": describe.install_url(),
    }
    try:
        context.update(_fork_blocks(request, get_gateway(), force))
    except GitHubUnavailable:
        context["forks_unavailable"] = f"{UNREACHABLE} Your repositories are not listed."
    if settings.LOCAL_MODE and request.GET.get("v") == "2":
        context["items"] = [
            _MockRow(row, list(row.cells), False, _MOCK_FACTS.get(row.pr.number))
            for fork in context.get("fork_blocks", [])
            if fork.block
            for row in fork.block.rows
        ]
        context["reasons"] = list(
            dict.fromkeys(r for fork in context.get("fork_blocks", []) for r in fork.reasons)
        )
        return render(request, "pulls/mine_v2_mockup.html", context)
    return render(request, "pulls/mine.html", context)
