"""The page of one pull request, in tabs: Overview, Commits (and one commit), Checks, Files
changed, and Agentic testing.

Every tab has the same pinned heading (title, facts, the tab bar with counts) and reads what it
shows through `PullData`, which draws it from GitHub's answers saved in the database and has old
ones checked after the page is sent (pulls.pagerefresh, `sync_state`).
A view reads everything before the template is drawn, so the heading's notice that GitHub could
not be reached covers the whole page. Starting a test begins on the Agentic testing tab, which
lists the tests with Autofill and Manual; a test's form has a page of its own (testing/new/), which
the runs views and the autofill views draw again through `render_test_form`.

The address names the repository as it is called now. One that names it by a name it had before
a rename or a transfer is sent on to the same tab under the name now (`follows_renames`).
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import wraps
from typing import Any
from urllib.parse import urlencode

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_safe

from accounts import repo_access
from accounts.access import needs_sign_in, project_decisions
from autofill import offer as autofill_offer
from autofill.models import FAILED as AUTOFILL_FAILED
from autofill.models import Autofill
from github import GitHubUnavailable, assigner, get_gateway
from github.gateway import FileList
from osaid_review import timing
from registry import get_registry
from runs import rerun
from runs import sync as run_sync
from runs.models import TestRun
from runs.pageforms import Bound, option_forms

from . import (
    checks_view,
    clock,
    commits_view,
    files_view,
    lookup,
    pagerefresh,
    picker,
    rail,
    reviews,
    tabstates,
    timeline,
)
from .access import forks_off_reason
from .checks import summarise
from .membership import Resolution
from .models import PullRequest
from .picker import Entry
from .prdata import PullData
from .render.sanitize import clean_html

# The tabs, in order, and where each lives under the pull request's own address
# GitHub's three, then after a divider the results about it, each with its state's glyph
# (pulls.tabstates): CI checks, the agentic review, the agentic tests
TABS = (
    ("overview", "Overview", ""),
    ("commits", "Commits", "commits/"),
    ("files", "Files changed", "files/"),
    ("checks", "CI checks", "checks/"),
    ("review", "Agentic review", "review/"),
    ("testing", "Agentic tests", "testing/"),
)
FIRST_RESULT_TAB = "checks"


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    url: str
    state: tabstates.TabState | None = None  # the result tabs' glyph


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


@timing.timed("pull_heading")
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
    tab bar, and which commits are the pull request's (`pr_commits`, the full shas, None when
    they could not be read), so that a commit shown by its short sha links to this app's page of
    it only when that page can show it (repo_tags.commit_link). Reads the pull request, its
    head's checks and its commits."""
    registry = get_registry()
    context = _context_project(request, resolution, context_project)
    detail = data.detail()  # first: it may move the saved head that later reads key on
    head_checks = data.head_checks()
    commits = data.commits()
    summary = summarise(head_checks) if head_checks else None
    states = tabstates.states(pr, summary)
    return {
        "title": pr.title,
        "pr": pr,
        "resolution": resolution,
        "projects": [registry.project(k).name for k in resolution.project_keys],
        "data": data,
        "detail": detail,
        "head_checks": summary,
        "tab_states": states,
        "agentic_review": states["agentic_review"],
        "first_result_tab": FIRST_RESULT_TAB,
        "pr_commits": frozenset(c.sha for c in commits) if commits is not None else None,
        "tab": tab,
        "tabs": [
            Tab(key, label, tab_url(pr, key, context), states.get(key)) for key, label, _ in TABS
        ],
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


# ---------------------------------------------------------------- Synced from GitHub


def _since(raw: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(raw), UTC)
    except (ValueError, OverflowError, OSError):
        return None


@require_safe
def sync_state(request: HttpRequest, owner: str, repo: str, number: str) -> JsonResponse:
    """What the heading asks every few seconds while it says it is checking GitHub: whether the
    check its page set going has finished (or could not reach GitHub), and whether a check found
    something new since the page began its reads (`since`, the heading's token). Reads only the
    database: the pull request is found as its page found it, and is not read from GitHub."""
    try:
        _, pr = lookup.find(owner, repo, int(number), get_gateway())
    except GitHubUnavailable:
        return JsonResponse(
            {"checking": False, "changed": False, "failed": True, "synced_seconds_ago": None}
        )
    found = pagerefresh.state(pr, _since(request.GET.get("since", "")))
    return JsonResponse(found.as_json(clock.now()))


# ---------------------------------------------------------------- Overview


def _fragment_url(pr: PullRequest, suffix: str, query: dict[str, str]) -> str:
    """The address a page asks for a part of itself after it is drawn (pulls.rail_checks,
    check_detail), with the page's own query where it matters."""
    kept = {key: value for key, value in query.items() if value}
    return f"{pr.path}{suffix}" + (f"?{urlencode(kept)}" if kept else "")


def rail_context(
    request: HttpRequest, pr: PullRequest, data: PullData, context: dict[str, Any]
) -> dict[str, Any]:
    """What the side rail needs on the Overview, Agentic review and Agentic tests tabs (the same
    rail on each): the head's CI checks, the reviews people left, where its assignees are changed
    ("" where the bot cannot change them: pulls.assign), and whether the Agentic review
    card offers to start one (reviews.offer.for_rail). The head's agentic review and the tests
    come from base_context and the template's runs_of. `rail_test` is the button for the first test
    (None on the Agentic tests tab, whose picker has it, and where the view found tests)."""
    from reviews import offer

    wants_test = context["tab"] != "testing" and not context.get("runs")
    return {
        "rail_test": _rail_test(request, pr, context["resolution"], context["context_project"])
        if wants_test
        else None,
        "rail": rail.build(data, context["head_checks"], defer=data.defers),
        "rail_checks_url": _fragment_url(
            pr, "rail-checks/", {"project": context["context_project"]}
        ),
        "reviews": reviews.for_page(pr, data.timeline()),
        "assign_url": _fragment_url(
            pr, "assignees/", {"tab": context["tab"], "project": context["context_project"]}
        )
        if assigner.available(pr.repo)
        else "",
        "review_offer": offer.for_rail(
            request,
            pr,
            context["resolution"],
            context["context_project"],
            context["agentic_review"],
        ),
    }


def _runs_of(pr: PullRequest, request: HttpRequest) -> list[TestRun]:
    """The pull request's tests, newest first, those still running checked on first."""
    runs = TestRun.objects.filter(pull_id=pr.pk).select_related("pull")
    runs = list(
        repo_access.for_request(request).visible(
            runs, project="project_key", strategy="strategy_key"
        )
    )
    run_sync.follow_active(runs, request)
    return runs


@require_safe
@follows_renames
def overview(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The description, the conversation, and the head's checks."""
    if "rerun" in request.GET or "strategy" in request.GET:
        # Choosing a strategy or testing again belongs to the strategy's form
        return HttpResponseRedirect(
            f"/pr/{owner}/{repo}/{int(number)}/testing/new/?{request.GET.urlencode()}"
        )
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return _unavailable(request)
    context = base_context(request, pr, resolution, data, "overview")
    runs = _runs_of(pr, request)
    context["runs"] = runs
    context.update(rail_context(request, pr, data, context))
    context["conversation"] = timeline.build(data.timeline(), pr, runs, context["head_checks"])
    detail = context["detail"]
    # GitHub's rendering of the description, cleaned; None when GitHub could not be reached
    context["description"] = clean_html(detail.body_html) if detail else None
    return render(request, "pulls/pr_overview.html", context)


@require_safe
@follows_renames
def rail_checks(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The side rail's CI checks box alone, with every failing check's details read: what the
    page asks for after it is drawn when some were left for later (pulls.rail)."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return HttpResponse(status=503)
    context = base_context(request, pr, resolution, data, "overview")
    context["rail"] = rail.build(data, context["head_checks"])
    context["rail_checks_url"] = ""
    return render(request, "pulls/_rail_checks.html", context)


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
        defer=data.defers,
    )
    if page is None:
        raise Http404("That commit is not part of this pull request.")
    context["page"] = page
    context["check_detail_url"] = _fragment_url(
        pr,
        "checks/detail/",
        {
            "sha": request.GET.get("sha", ""),
            "check": request.GET.get("check", ""),
            "project": context["context_project"],
        },
    )
    return render(request, "pulls/pr_checks.html", context)


@require_safe
@follows_renames
def check_detail(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The Checks tab's open check alone, with its steps, annotations and log read: what the tab
    asks for after it is drawn when they were left for later (pulls.checks_view). Takes the
    tab's own ?sha= and ?check=."""
    try:
        resolution, pr, data = _find(owner, repo, number)
    except GitHubUnavailable:
        return HttpResponse(status=503)
    context = base_context(request, pr, resolution, data, "checks")
    page = checks_view.build_checks(
        pr,
        data,
        context["context_project"],
        request.GET.get("sha", "").strip().lower(),
        request.GET.get("check", ""),
    )
    if page is None or page.detail is None:
        raise Http404("That check is not part of this pull request.")
    context["page"] = page
    context["check_detail_url"] = ""
    return render(request, "pulls/_check_detail.html", context)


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


@dataclass(frozen=True)
class TestChoice:
    """One test on the Agentic testing tab: what the picker says of it, where its form is, whether
    an agent may fill it in, and the person's latest autofill of it."""

    __test__ = False  # not a pytest class

    entry: Entry
    manual_url: str  # "" when nobody can use it here
    autofill: bool
    last_autofill: Autofill | None = None


def manual_url(pr: PullRequest, project_key: str, strategy_key: str, **more: Any) -> str:
    """The address of one strategy's form: ?project=&strategy= and any of runner=, rerun=."""
    query = {"project": project_key, "strategy": strategy_key}
    query |= {key: str(value) for key, value in more.items() if value}
    return f"{pr.path}testing/new/?{urlencode(query)}"


def _latest_autofills(request: HttpRequest, pr: PullRequest) -> dict[str, Autofill]:
    """The person's latest autofill of each strategy of this pull request, by entry value."""
    found: dict[str, Autofill] = {}
    if not request.user.is_authenticated:
        return found
    for autofill in Autofill.objects.filter(pull_id=pr.pk, requested_by=request.user).order_by(
        "-created_at"
    )[:20]:
        found.setdefault(f"{autofill.project_key}/{autofill.strategy_key}", autofill)
    return found


def _choices(
    request: HttpRequest, pr: PullRequest, resolution: Resolution, context_key: str
) -> tuple[picker.Picker | None, list[TestChoice], str]:
    """The picker, its tests in order, and the sentence for a person who has used up the day's
    autofills ("" for one who has not). A closed pull request has none."""
    if not pr.is_open:
        return None, [], ""
    chosen = picker.build(
        get_registry(),
        resolution,
        project_decisions(request),
        request.user.get_username(),
        context_key or None,
    )
    latest = _latest_autofills(request, pr)
    choices = [
        TestChoice(
            entry,
            manual_url(pr, entry.project_key, entry.strategy_key) if entry.enabled else "",
            autofill_offer.offered(entry),
            latest.get(entry.value),
        )
        for entry in chosen.entries
    ]
    blocked = autofill_offer.used_up(request.user) if any(c.autofill for c in choices) else ""
    return chosen, choices, blocked


@dataclass(frozen=True)
class RailTest:
    """The Agentic tests card's button while the pull request has no test: the person's own
    autofill of it to open, one to start, or the empty form."""

    entry: Entry
    manual_url: str
    autofill: bool
    last_autofill: Autofill | None = None


def _rail_test(
    request: HttpRequest, pr: PullRequest, resolution: Resolution, context_key: str
) -> RailTest | None:
    """The first test the picker lists, None when this person cannot use it."""
    _, choices, blocked = _choices(request, pr, resolution, context_key)
    first = next((c for c in choices if c.entry.is_option), None)
    if first is None or not first.manual_url:
        return None
    entry = first.entry
    setup = get_registry().project(entry.project_key).strategy(entry.strategy_key).autofill
    if not first.autofill or setup is None or not setup.rail_button:
        return RailTest(entry, first.manual_url, False)
    last = first.last_autofill
    if last is not None and last.status == AUTOFILL_FAILED:
        last = None
    return RailTest(entry, first.manual_url, not blocked, last)


def render_pull(
    request: HttpRequest,
    pr: PullRequest,
    resolution: Resolution,
    *,
    context_project: str = "",
    error: str = "",
    status: int = 200,
) -> HttpResponse:
    """The Agentic testing tab: the pull request's tests, then each test that applies, with its
    access line and two ways to its form: Autofill (an agent fills it in) and Manual. `error`
    says why a request for an autofill was refused."""
    registry = get_registry()
    context_key = _context_project(request, resolution, context_project)
    chosen, choices, blocked = _choices(request, pr, resolution, context_key)
    data = PullData(pr)
    context = base_context(request, pr, resolution, data, "testing", context_project=context_key)
    forks_off = ""
    if resolution.forks_off:  # a fork only shown: why there is no test, rather than "none set up"
        forks_off = forks_off_reason(*(registry.project(k) for k in resolution.project_keys))
    context.update(
        {
            **rail_context(request, pr, data, context),
            "picker": chosen,
            "choices": choices,
            "autofill_blocked": blocked,
            "error": error,
            "forks_off": forks_off,
        }
    )
    return render(request, "pulls/pr_testing.html", context, status=status)


@require_safe
@follows_renames
def testing(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The tab. An older address that named a strategy, a runner or a run to test again goes to
    that strategy's form instead."""
    if any(key in request.GET for key in ("strategy", "rerun", "runner")):
        return HttpResponseRedirect(
            f"/pr/{owner}/{repo}/{int(number)}/testing/new/?{request.GET.urlencode()}"
        )
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), follow_renames=True)
    except GitHubUnavailable:
        return _unavailable(request)
    return render_pull(request, pr, resolution, context_project=request.GET.get("project", ""))


def render_test_form(
    request: HttpRequest,
    pr: PullRequest,
    resolution: Resolution,
    *,
    project_key: str,
    strategy_key: str,
    runner: str = "",
    bound: Bound | None = None,
    error: str = "",
    note: str = "",
    status: int = 200,
    autofill: Autofill | None = None,
    form: bool = True,
) -> HttpResponse:
    """One strategy's page under the pull request's heading: its form, filled in from `bound`
    (what the person sent, an earlier run's values, or an autofill's), with `error` (why a start
    was refused) or `note` above it. With `autofill`, the page is that autofill's: waiting,
    failed, or (`form`) its values to check, each field with the agent's reason. The runs views
    and the autofill views draw it too."""
    registry = get_registry()
    context_key = _context_project(request, resolution, project_key)
    chosen = picker.build(
        registry,
        resolution,
        project_decisions(request),
        request.user.get_username(),
        context_key or None,
        f"{project_key}/{strategy_key}",
        runner,
    )
    value = f"{project_key}/{strategy_key}"
    entry = next((e for e in chosen.entries if e.is_option and e.value == value), None)
    if entry is None and not (error or note or autofill):
        raise Http404("That test is not offered for this pull request.")
    option = None
    if entry is not None and entry.enabled and pr.is_open and form:
        entry = replace(entry, selected=True)
        reasons = autofill.reasons if autofill is not None else None
        forms = option_forms(
            request.user, registry, picker.Picker((entry,)), resolution, bound, reasons
        )
        option = forms[0] if forms else None
    data = PullData(pr)
    context = base_context(request, pr, resolution, data, "testing", context_project=context_key)
    can_autofill = entry is not None and pr.is_open and autofill_offer.offered(entry)
    form_url = manual_url(pr, project_key, strategy_key) if entry else ""
    context.update(
        {
            "title": entry.title if entry else "Run a test",
            "entry": entry,
            "option": option,
            "error": error,
            "note": note,
            "autofill": autofill,
            "can_autofill": can_autofill,
            "autofill_blocked": autofill_offer.used_up(request.user) if can_autofill else "",
            "manual_url": form_url,
            "sign_in_first": entry is not None
            and pr.is_open
            and needs_sign_in(request, project_key),
            "sign_in_next": request.get_full_path() if request.method == "GET" else form_url,
        }
    )
    return render(request, "pulls/pr_testing_new.html", context, status=status)


def _asked(query) -> tuple[str, str]:
    """(project, strategy) from ?project=&strategy=, where an older address wrote the strategy as
    "project/strategy"."""
    project = query.get("project", "")[:64]
    strategy = query.get("strategy", "")[:130]
    if "/" in strategy:
        project, _, strategy = strategy.partition("/")
    elif "." in strategy:
        project, _, strategy = strategy.partition(".")
    return project[:64], strategy[:64]


@require_safe
@follows_renames
def testing_new(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """One strategy's form, to fill in by hand: ?project=&strategy=, with ?runner= one of its
    runners, and ?rerun=<run id> its values from an earlier run of this pull request."""
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), follow_renames=True)
    except GitHubUnavailable:
        return _unavailable(request)
    project_key, strategy_key = _asked(request.GET)
    bound, note = None, ""
    if request.GET.get("rerun", "").isdecimal():
        selected, bound, note = rerun.fill(
            pr, int(request.GET["rerun"]), f"{project_key}/{strategy_key}"
        )
        project_key, _, strategy_key = selected.partition("/")
    if not strategy_key:  # no test named: the tab lists them
        return HttpResponseRedirect(tab_url(pr, "testing", _context_project(request, resolution)))
    return render_test_form(
        request,
        pr,
        resolution,
        project_key=project_key,
        strategy_key=strategy_key,
        runner=request.GET.get("runner", "")[:64],
        bound=bound,
        note=note,
    )
