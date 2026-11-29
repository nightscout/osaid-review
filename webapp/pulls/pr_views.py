"""The page of one pull request, in tabs: Overview, Commits (and one commit), Checks, Files
changed, and Agentic testing.

Every tab has the same pinned heading (title, facts, the tab bar with counts) and reads what it
shows through `PullData`, which keeps GitHub's answers briefly so moving between tabs is cheap.
A view reads everything before the template is drawn, so the heading's notice that GitHub could
not be reached covers the whole page. Starting a test lives on the Agentic testing tab; the
runs views draw it again (with the person's choices) through `render_pull`.

The address names the repository as it is called now. One that names it by a name it had before
a rename or a transfer is sent on to the same tab under the name now (`follows_renames`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any
from urllib.parse import urlencode

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_safe

from accounts.access import project_decisions
from github import GitHubUnavailable, get_gateway
from github.gateway import FileList
from registry import get_registry, repo_names
from runs import rerun
from runs import sync as run_sync
from runs.models import TestRun
from runs.pageforms import Bound, OptionForm, option_forms

from . import checks_view, commits_view, files_view, lookup, picker, rail, reviews, timeline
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


def follows_renames(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """A tab whose address names the repository by a name it had redirects to the same tab,
    with the same query, under the repository's name now."""

    @wraps(view)
    def wrapped(request: HttpRequest, owner: str, repo: str, number: str, **kwargs: Any):
        try:
            return view(request, owner, repo, number, **kwargs)
        except lookup.Renamed as moved:
            prefix = f"/pr/{owner}/{repo}/"
            rest = request.path[len(prefix) :] if request.path.startswith(prefix) else ""
            query = request.META.get("QUERY_STRING", "")
            path = escape_uri_path(f"/pr/{moved.full_name}/{rest}")
            return HttpResponseRedirect(f"{path}?{query}" if query else path)

    return wrapped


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
    detail = data.detail()  # first: it may move the saved head that later reads key on
    head_checks = data.head_checks()
    return {
        "title": pr.title,
        "pr": pr,
        "resolution": resolution,
        "projects": [registry.project(k).name for k in resolution.project_keys],
        "data": data,
        "detail": detail,
        "head_checks": summarise(head_checks) if head_checks else None,
        "tab": tab,
        "tabs": [Tab(key, label, tab_url(pr, key, context)) for key, label, _ in TABS],
        "tab_urls": {key: tab_url(pr, key, context) for key, _, _ in TABS},
        "context_project": context,
        "back_url": f"/p/{context}/" if context else "/",
    }


def _find(owner: str, repo: str, number: str) -> tuple[Resolution, PullRequest, PullData]:
    """Raises Http404 or GitHubUnavailable (see lookup.find). Reads the pull request as GitHub
    says it is now before anything else, so a push since the saved copy moves the head every
    later read keys on."""
    gateway = get_gateway()
    resolution, pr = lookup.find(owner, repo, int(number), gateway, follow_renames=True)
    data = PullData(pr, gateway)
    data.detail()
    return resolution, pr, data


# ---------------------------------------------------------------- Overview


def _runs_of(pr: PullRequest, request: HttpRequest) -> list[TestRun]:
    """The pull request's tests, newest first, those still running checked on first."""
    runs = list(TestRun.objects.filter(pull_id=pr.pk).select_related("pull"))
    run_sync.follow_active(runs, request)
    return runs


@require_safe
@follows_renames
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
    context["reviews"] = reviews.for_page(pr, data.timeline())
    context["conversation"] = timeline.build(data.timeline(), pr, runs, context["head_checks"])
    detail = context["detail"]
    # GitHub's rendering of the description, cleaned; None when GitHub could not be reached
    context["description"] = clean_html(detail.body_html) if detail else None
    return render(request, "pulls/pr_overview.html", context)


# ---------------------------------------------------------------- Commits


@require_safe
@follows_renames
def commits(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The pull request's commits, by day."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "commits")
    found = data.commits()
    rows = commits_view.commit_rows(pr, data, found or [], context["context_project"])
    context["days"] = commits_view.by_day(rows)
    context["loaded"] = found is not None
    return render(request, "pulls/pr_commits.html", context)


def _diff_for(
    pr: PullRequest, resolution: Resolution, data: PullData, files: FileList | None, **where: Any
) -> files_view.DiffView | None:
    if files is None:
        return None
    return files_view.build_diff(pr, data, resolution.project_keys, files, **where)


@require_safe
@follows_renames
def commit(request: HttpRequest, owner: str, repo: str, number: str, sha: str) -> HttpResponse:
    """One of the pull request's commits: its message and its diff."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    found = data.find_commit(sha)
    if found is None and not data.unavailable:
        raise Http404("That commit is not part of this pull request.")
    context = base_context(request, pr, resolution, data, "commits")
    project = context["context_project"]
    if found is not None:
        rows = commits_view.commit_rows(pr, data, data.commits() or [], project)
        row = next(r for r in rows if r.commit.sha == found.sha)
        context.update({"row": row, "body": commits_view.body_of(found)})
        diff = data.commit_diff(found.sha)
        context["diff"] = _diff_for(
            pr,
            resolution,
            data,
            diff.files if diff else None,
            notes_at=found.sha,
            threads_on=frozenset({found.sha}),
            view_at=found.sha,
            github_diff_url=row.github_url,
        )
    return render(request, "pulls/pr_commit.html", context)


# ---------------------------------------------------------------- Checks


@require_safe
@follows_renames
def checks(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The checks of one commit (the head unless ?sha= names another), one of them opened."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "checks")
    page = checks_view.build_checks(
        pr,
        data,
        context["context_project"],
        request.GET.get("sha", "").strip().lower(),
        request.GET.get("check", ""),
    )
    if page is None:
        raise Http404("That commit is not part of this pull request.")
    context["page"] = page
    return render(request, "pulls/pr_checks.html", context)


# ---------------------------------------------------------------- Files changed


@require_safe
@follows_renames
def files(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The files the pull request changes: all commits, one (?commits=<sha>) or a range
    (?commits=<a>..<b>)."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    commit_list = data.commits()
    selection = files_view.ALL
    if request.GET.get("commits", "").strip():
        if commit_list is not None:
            parsed = files_view.parse_selection(request.GET["commits"], commit_list, data)
            if parsed is None:
                raise Http404("That commit is not part of this pull request.")
            selection = parsed
        elif not data.unavailable:
            raise Http404("That commit is not part of this pull request.")
    context = base_context(request, pr, resolution, data, "files")
    project = context["context_project"]
    github = f"https://github.com/{pr.repo}"
    first, last = selection.first, selection.last
    listed: FileList | None
    if first is None or last is None:
        listed, notes_at, view_at = data.files(), pr.head_sha, pr.head_sha
        threads_on, diff_url = None, f"{pr.github_url}/files"
    else:
        notes_at = view_at = last.sha
        threads_on, diff_url = selection.shas, f"{github}/commit/{last.sha}"
        if selection.kind == "one":
            one = data.commit_diff(first.sha)
            listed = one.files if one else None
        else:
            listed = data.compare(first.parents[0], last.sha) if first.parents else None
    diff = _diff_for(
        pr,
        resolution,
        data,
        listed,
        notes_at=notes_at,
        threads_on=threads_on,
        view_at=view_at,
        github_diff_url=diff_url,
    )
    context["diff"] = diff
    context["selection"] = selection
    if commit_list:
        shorts = commits_view.short_shas(commit_list)
        context["picker"] = files_view.build_picker(pr, commit_list, selection, shorts, project)
    return render(request, "pulls/pr_files.html", context)


# ---------------------------------------------------------------- Agentic testing


def render_pull(
    request: HttpRequest,
    pr: PullRequest,
    resolution: Resolution,
    *,
    context_project: str = "",
    selected: str | None = None,
    runner: str = "",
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
            runner,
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
            "repo_clash": repo_names.clashing(
                [
                    pr.repo,
                    *(
                        run.repo
                        for form in forms
                        for choice in form.runners
                        if choice.limits
                        for run in choice.limits.active
                    ),
                ]
            ),
        }
    )
    return render(request, "pulls/pr_testing.html", context, status=status)


@require_safe
@follows_renames
def testing(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """`?strategy=` preselects a strategy and `?runner=` one of its runners; `?rerun=<run id>`
    fills its form from an earlier run."""
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), follow_renames=True)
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
        runner=request.GET.get("runner", "")[:64],
        bound=bound,
        rerun_note=note,
    )
