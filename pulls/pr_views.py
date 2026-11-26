"""The page of one pull request, in tabs: Overview, Commits (and one commit), Checks, Files
changed, and Agentic testing.

Every tab has the same pinned heading (title, facts, the tab bar with counts) and reads what it
shows through `PullData`, which keeps GitHub's answers briefly so moving between tabs is cheap.
A view reads everything before the template is drawn, so the heading's notice that GitHub could
not be reached covers the whole page. Starting a test lives on the Agentic testing tab; the
runs views draw it again (with the person's choices) through `render_pull`.
"""

from dataclasses import dataclass
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_safe

from accounts.access import project_decisions
from github import GitHubUnavailable, get_gateway
from registry import get_registry
from runs import rerun
from runs import sync as run_sync
from runs.models import TestRun
from runs.pageforms import Bound, OptionForm, option_forms

from . import lookup, picker, rail, timeline
from .checks import summarise
from .membership import Resolution
from .models import PullRequest
from .prdata import PullData
from .render.sanitize import clean_html

# The tabs, in order, and where each lives under the pull request's own address
TABS = (
    ("overview", "Overview", ""),
    ("commits", "Commits", "commits/"),
    ("checks", "Checks", "checks/"),
    ("files", "Files changed", "files/"),
    ("testing", "Agentic testing", "testing/"),
)


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    url: str


def tab_url(pr: PullRequest, key: str, context_project: str = "") -> str:
    """The address of one tab, carrying the project the page was opened from."""
    suffix = next(path for name, _, path in TABS if name == key)
    query = f"?{urlencode({'project': context_project})}" if context_project else ""
    return f"{pr.path}{suffix}{query}"


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


def _context_project(request: HttpRequest, resolution: Resolution, given: str | None = None) -> str:
    key = request.GET.get("project", "") if given is None else given
    return key if key in resolution.project_keys else ""


def base_context(
    request: HttpRequest,
    pr: PullRequest,
    resolution: Resolution,
    data: PullData,
    tab: str,
    *,
    context_project: str | None = None,
) -> dict:
    """What every tab's template needs: the pull request, its heading's facts and counts, the
    tab bar. Reads the pull request and its head's checks."""
    registry = get_registry()
    context = _context_project(request, resolution, context_project)
    head_checks = data.head_checks()
    return {
        "title": pr.title,
        "pr": pr,
        "resolution": resolution,
        "projects": [registry.project(k).name for k in resolution.project_keys],
        "data": data,
        "detail": data.detail(),
        "head_checks": summarise(head_checks) if head_checks else None,
        "tab": tab,
        "tabs": [Tab(key, label, tab_url(pr, key, context)) for key, label, _ in TABS],
        "tab_urls": {key: tab_url(pr, key, context) for key, _, _ in TABS},
        "context_project": context,
        "back_url": f"/p/{context}/" if context else "/",
    }


def _find(owner: str, repo: str, number: str) -> tuple[Resolution, PullRequest, PullData]:
    """Raises Http404 or GitHubUnavailable (see lookup.find)."""
    gateway = get_gateway()
    resolution, pr = lookup.find(owner, repo, int(number), gateway)
    return resolution, pr, PullData(pr, gateway)


# ---------------------------------------------------------------- Overview


def _runs_of(pr: PullRequest, request: HttpRequest) -> list[TestRun]:
    """The pull request's tests, newest first, those still running checked on first."""
    runs = list(TestRun.objects.filter(pull_id=pr.pk).select_related("pull"))
    run_sync.follow_active(runs, request)
    return runs


@require_safe
def overview(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The description, the conversation, and the head's checks."""
    if "rerun" in request.GET or "strategy" in request.GET:
        # Choosing a strategy or testing again belongs to the Agentic testing tab
        return HttpResponseRedirect(
            f"/pr/{owner}/{repo}/{int(number)}/testing/?{request.GET.urlencode()}"
        )
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "overview")
    runs = _runs_of(pr, request)
    context["runs"] = runs
    context["rail"] = rail.build(data, context["head_checks"])
    context["conversation"] = timeline.build(data.timeline(), pr, runs, context["head_checks"])
    detail = context["detail"]
    # GitHub's rendering of the description, cleaned; None when GitHub could not be reached
    context["description"] = clean_html(detail.body_html) if detail else None
    return render(request, "pulls/pr_overview.html", context)


# ---------------------------------------------------------------- Commits


@require_safe
def commits(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The pull request's commits, by day."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "commits")
    context["commits"] = data.commits()
    return render(request, "pulls/pr_commits.html", context)


@require_safe
def commit(request: HttpRequest, owner: str, repo: str, number: str, sha: str) -> HttpResponse:
    """One of the pull request's commits: its message and its diff."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "commits")
    context["commit"] = data.find_commit(sha)
    return render(request, "pulls/pr_commit.html", context)


# ---------------------------------------------------------------- Checks


@require_safe
def checks(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The checks of one commit (the head unless ?sha= names another), one of them opened."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "checks")
    return render(request, "pulls/pr_checks.html", context)


# ---------------------------------------------------------------- Files changed


@require_safe
def files(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The files the pull request changes: all commits, one (?commit=) or a range (?commits=)."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "files")
    return render(request, "pulls/pr_files.html", context)


# ---------------------------------------------------------------- Agentic testing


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
    """The Agentic testing tab: the pull request's tests, the strategy picker with a form for
    each option. `bound` redraws one option's form with what the person sent, and `error` says
    why a start was refused. The runs views call this to show the form again."""
    registry = get_registry()
    context_key = _context_project(request, resolution, context_project)
    chosen = None
    forms: list[OptionForm] = []
    if pr.is_open:
        chosen = picker.build(
            registry,
            resolution,
            project_decisions(request),
            request.user.get_username(),
            context_key or None,
            selected,
        )
        forms = option_forms(request.user, registry, chosen, resolution, bound)
    data = PullData(pr)
    context = base_context(request, pr, resolution, data, "testing", context_project=context_key)
    context.update(
        {
            "rail": rail.build(data, context["head_checks"]),
            "picker": chosen,
            "forms": forms,
            "error": error,
            "rerun_note": rerun_note,
        }
    )
    return render(request, "pulls/pr_testing.html", context, status=status)


@require_safe
def testing(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """`?strategy=` preselects a strategy; `?rerun=<run id>` fills its form from an earlier run."""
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
