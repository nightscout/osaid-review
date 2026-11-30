"""Starting a test (the confirm step, then the start) and the page of a run.

Both steps are POST with CSRF, and both check everything again from the registry and the saved
pull request: the confirm page is only a restatement, never an authority.
"""

import logging

from django.core.files.storage import default_storage
from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.access import decide_now
from github import GitHubUnavailable, get_gateway
from pulls import lookup, text
from pulls.pr_views import manual_url, render_test_form
from pulls.prdata import PullData
from registry import repo_names
from registry.describe import minutes_words
from runs.pageforms import Bound

from . import execution, listing, progress, results, sync
from .models import AuditEvent, TestRun
from .start import (
    InvalidValues,
    Prepared,
    Refused,
    audit,
    check_limits,
    command_for,
    prepare,
    start_run,
)

logger = logging.getLogger(__name__)

# What the report of a run may do once it is opened: nothing. It is untrusted HTML, so it runs no
# script, loads nothing but images inlined in it, and is treated as a page of its own.
REPORT_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"

CANCEL_NO_ACCESS = (
    "You no longer have access to start tests in this project, so you cannot stop this run."
)
CANCEL_UNCONFIRMED = (
    "GitHub could not confirm your access just now, so this run was not stopped. "
    "Try again in a moment."
)

# The start reads the pull request (and its repository) from GitHub there and then, and starts
# nothing on a saved copy
UNCONFIRMED = (
    "GitHub could not confirm this pull request is still open, so nothing was started. "
    "Try again in a moment."
)


def _unavailable(request: HttpRequest, message: str = "") -> HttpResponse:
    context = {"title": "Pull request", "message": message}
    return render(request, "pulls/unavailable.html", context, status=503)


def _selected(post) -> str:
    return f"{post.get('project', '')}/{post.get('strategy', '')}"


def _runner(post) -> str:
    return str(post.get("runner", ""))[:64]


def _request_values(post) -> dict:
    """What the person sent, as far as it can be stated without a valid form: for the audit
    entry of a refusal."""
    return {key[:64]: value[:200] for key, value in post.items() if key.startswith("f_")}


def _audit_refusal(
    request: HttpRequest, pr, post, detail: str, *, repo: str = "", number: int | None = None
) -> None:
    audit(
        AuditEvent.START_REFUSED,
        request.user.get_username(),
        project_key=post.get("project", "")[:64],
        strategy_key=post.get("strategy", "")[:64],
        pr=pr,
        inputs=_request_values(post),
        detail=detail,
        repo=repo,
        number=number,
    )


def _warning(prepared: Prepared) -> tuple[str, str] | None:
    """What the person must know before code from outside the team runs on someone's machines."""
    pr = prepared.pr
    reasons = []
    if pr.is_fork or prepared.resolution.fork:
        reasons.append("a fork")
    if pr.first_time:
        reasons.append("a first-time contributor")
    if not reasons:
        return None
    return (
        f"This pull request comes from {', by '.join(reasons)}.",
        "The test builds and runs that person's code on the machines named below. "
        "Read the changes on GitHub before you continue.",
    )


def _confirm_page(
    request: HttpRequest, prepared: Prepared, *, refusal: Refused | None = None, status: int = 200
) -> HttpResponse:
    pr, strategy, runner, form = prepared.pr, prepared.strategy, prepared.runner, prepared.form
    here = execution.runs_here(runner.driver)
    live = execution.runs_for_real()
    return render(
        request,
        "runs/confirm.html",
        {
            "title": "Start this test?",
            "pr": pr,
            "project": prepared.project,
            "strategy": strategy,
            "runner": runner,
            "resolution": prepared.resolution,
            "warning": _warning(prepared),
            "options": form.options(),
            "instructions": form.instructions(),
            "carried": form.carried(),
            "updated": text.ago(pr.updated_at),
            "takes": f"Usually {minutes_words(*runner.typical_minutes)}."
            if runner.typical_minutes
            else "",
            "saved_copy": pr.saved_copy,
            "saved_ago": text.ago(pr.seen_at),
            "refusal": refusal,
            "show_outcome": execution.offers_outcome(),
            "outcome_label": execution.OUTCOME_LABEL,
            "outcome_choices": execution.OUTCOME_CHOICES,
            "real_run_elsewhere": live and not here,
            "runs_here_for_real": live and here,
            "token_account": execution.token_account() if live and not here else None,
            "back_url": f"{pr.path}test/",
            "start_url": f"{pr.path}test/start/",
        },
        status=status,
    )


def _form_page(request, pr, resolution, post, **kwargs) -> HttpResponse:
    """The strategy's form again, as the person sent it."""
    return render_test_form(
        request,
        pr,
        resolution,
        project_key=str(post.get("project", ""))[:64],
        strategy_key=str(post.get("strategy", ""))[:64],
        runner=_runner(post),
        **kwargs,
    )


def _refused_page(request, pr, resolution, post, refused: Refused) -> HttpResponse:
    """Back to the strategy's form as it was, with the reason a start was refused. A limit is
    stated by the form itself, which is drawn from the current counts."""
    return _form_page(
        request,
        pr,
        resolution,
        post,
        bound=Bound(_selected(post), post),
        error="" if refused.status == 429 else refused.message,
        status=refused.status,
    )


def _invalid_page(request, pr, resolution, post) -> HttpResponse:
    return _form_page(request, pr, resolution, post, bound=Bound(_selected(post), post))


def _command_page(request: HttpRequest, prepared: Prepared) -> HttpResponse:
    """What a runner that starts nothing gives: the command to run, for these values."""
    pr = prepared.pr
    return render(
        request,
        "runs/command.html",
        {
            "title": "Run this test yourself",
            "pr": pr,
            "project": prepared.project,
            "strategy": prepared.strategy,
            "runner": prepared.runner,
            "options": prepared.form.options(),
            "instructions": prepared.form.instructions(),
            "carried": prepared.form.carried(),
            "command": command_for(prepared),
            "back_url": f"{pr.path}test/",
        },
    )


@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """POST of the form: check it and show what would run, or for a runner that starts nothing,
    the command. Starts nothing. A GET goes back to the pull request page. "Back" (a POST with
    `back`) shows the form again with every choice."""
    if request.method != "POST":
        return HttpResponseRedirect(f"/pr/{owner}/{repo}/{int(number)}/testing/")
    post = request.POST
    back = "back" in post
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=not back)
        if back:
            return _form_page(
                request, pr, resolution, post, bound=Bound(_selected(post), post, show_errors=False)
            )
        try:
            prepared = prepare(request, resolution, pr, post)
        except Refused as refused:
            _audit_refusal(request, pr, post, refused.message)
            return _refused_page(request, pr, resolution, post, refused)
        except InvalidValues:
            return _invalid_page(request, pr, resolution, post)
        if not prepared.starts:
            return _command_page(request, prepared)
        try:
            check_limits(request.user, prepared)
        except Refused as refused:
            if refused.duplicate is not None:
                return _confirm_page(request, prepared, refusal=refused, status=refused.status)
            return _refused_page(request, pr, resolution, post, refused)
    except GitHubUnavailable:
        return _unavailable(request)
    return _confirm_page(request, prepared)


def _unconfirmed(
    request: HttpRequest, full_name: str, number: int, post, failed: lookup.Unconfirmed
) -> HttpResponse:
    """The start could not read the pull request or its repository from GitHub: it is refused,
    on record, and the form is shown again with the reason. With nothing saved to show (a
    request no page of this app sent), only the reason."""
    pr, resolution = failed.saved, failed.resolution
    _audit_refusal(request, pr, post, UNCONFIRMED, repo=full_name, number=number)
    if pr is None or resolution is None or not resolution.members or not resolution.readable:
        return _unavailable(request, UNCONFIRMED)
    return _refused_page(request, pr, resolution, post, Refused(UNCONFIRMED, status=503))


@require_POST
def start(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """POST of the confirm page: check everything again, then start the run and open its page.
    The pull request and its repository are read from GitHub now, never from a saved copy."""
    post = request.POST
    try:
        try:
            resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), strict=True)
        except lookup.Unconfirmed as failed:
            return _unconfirmed(request, f"{owner}/{repo}", int(number), post, failed)
        try:
            prepared = prepare(request, resolution, pr, post, live=True)
        except Refused as refused:
            _audit_refusal(request, pr, post, refused.message)
            return _refused_page(request, pr, resolution, post, refused)
        except InvalidValues as invalid:
            errors = "; ".join(
                f"{name}: {' '.join(messages)}" for name, messages in invalid.form.errors.items()
            )
            _audit_refusal(request, pr, post, f"The values do not fit the form. {errors}")
            return _invalid_page(request, pr, resolution, post)
        if not prepared.starts:
            refused = Refused(f"{prepared.runner.label} starts nothing here: it gives a command.")
            _audit_refusal(request, pr, post, refused.message)
            return _refused_page(request, pr, resolution, post, refused)
        try:
            check_limits(request.user, prepared)
        except Refused as refused:
            _audit_refusal(request, pr, post, refused.message)
            if refused.duplicate is not None:
                return _confirm_page(request, prepared, refusal=refused, status=refused.status)
            return _refused_page(request, pr, resolution, post, refused)
    except GitHubUnavailable:
        return _unavailable(request)
    run = start_run(request.user, prepared, post.get("outcome", ""))
    return HttpResponseRedirect(run.path)


def _stopped_text(run: TestRun) -> str:
    """What stopped a run that ended without finishing, in plain words."""
    if run.conclusion == "cancelled":
        who = f" by {run.cancelled_by_login}" if run.cancelled_by_login else ""
        return f"Cancelled{who}. What it had done was discarded, so there is no result."
    if run.conclusion == "timed_out":
        step = run.failed_step
        return (
            f'The run timed out at the step "{step}". There is no verdict.'
            if step
            else "The run timed out. There is no verdict."
        )
    step = run.failed_step
    return (
        f'The run failed at the step "{step}". There is no verdict.'
        if step
        else "The run failed. There is no verdict."
    )


def _audit_cancel_refusal(run: TestRun, login: str, detail: str) -> None:
    AuditEvent.objects.create(
        action=AuditEvent.CANCEL_REFUSED,
        login=login,
        project_key=run.project_key,
        strategy_key=run.strategy_key,
        run=run,
        pull_id=run.pull_id,
        repo=run.repo,
        number=run.number,
        inputs=run.inputs,
        detail=detail,
    )


def _can_cancel(request: HttpRequest, run: TestRun) -> bool:
    """Cancel is offered to the person who started the run, while it is active, when the strategy
    can cancel. The server checks all of it again, and the person's access, on the POST."""
    return "cancel" in run.capabilities and run.is_active and run.requested_by_id == request.user.pk


def _rerun_url(run: TestRun) -> str:
    return manual_url(
        run.pull, run.project_key, run.strategy_key, runner=run.runner_key, rerun=run.pk
    )


def _pull_commits(run: TestRun) -> frozenset[str] | None:
    """The full shas of the pull request's commits, for the page to link a commit that is still
    one of them to the pull request's page of it (repo_tags.commit_link). Read only once the pull
    request has moved on from the commit the run was started on, the head, which is known to be
    one of them without reading. Through the cache the pull request's tabs share; None when it is
    not read or cannot be: the page then links any other commit to GitHub."""
    if not run.newer_commits:
        return None
    commits = PullData(run.pull).commits()
    return frozenset(commit.sha for commit in commits) if commits is not None else None


def _run_context(request: HttpRequest, run: TestRun, **extra) -> dict:
    return {
        "title": f"Test of {repo_names.display(run.pull.repo)} #{run.pull.number}",
        "run": run,
        "pr_url": f"{run.pull.path}?project={run.project_key}",
        "ago": text.ago(run.created_at),
        # only a run the stand-in played is marked: a real run started from local mode is not
        "stand_in_note": execution.STAND_IN_NOTE if run.stand_in else None,
        "progress": progress.for_page(run),
        "provides": run.provides,
        "tested": results.tested_commit(run),
        "pr_commits": _pull_commits(run),
        "stopped": _stopped_text(run) if run.state == "completed" else "",
        "can_cancel": _can_cancel(request, run),
        "retired": not _strategy_exists(run),
        # a comment written for a verdict that could not be read would contradict the page
        "show_comment": not (run.results_state == "too_large" and not run.verdict),
        "rerun_url": _rerun_url(run),
        **extra,
    }


def _strategy_exists(run: TestRun) -> bool:
    from .templatetags.run_tags import strategy_exists

    return strategy_exists(run.project_key, run.strategy_key)


@require_safe
def run_page(request: HttpRequest, run_id: int) -> HttpResponse:
    """One run: what it is, where it has got to, how it ended, and exactly what was asked."""
    run = get_object_or_404(TestRun.objects.select_related("pull__repository"), pk=run_id)
    sync.follow(run)
    return render(request, "runs/run.html", _run_context(request, run))


@require_safe
def run_status(request: HttpRequest, run_id: int) -> JsonResponse:
    """The run's state for the page that polls it. Asks the driver first when what is saved is
    older than RUN_SYNC_SECONDS (and collects the result when it sees the run complete)."""
    run = get_object_or_404(TestRun, pk=run_id)
    sync.follow(run)
    response = JsonResponse(progress.for_json(run))
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
def run_cancel(request: HttpRequest, run_id: int) -> HttpResponse:
    """Stop a run. Only the person who started it, only while it is active, only when the
    strategy can cancel, and only if they still pass the access rule of the run's own project,
    asked of GitHub now. If GitHub cannot say, nothing is stopped."""
    run = get_object_or_404(TestRun.objects.select_related("pull__repository"), pk=run_id)
    login = request.user.get_username()
    if run.requested_by_id != request.user.pk:
        return HttpResponse("Only the person who started this test can stop it.", status=403)
    try:
        decision = decide_now(request, run.project_key)
    except GitHubUnavailable:
        _audit_cancel_refusal(run, login, CANCEL_UNCONFIRMED)
        return HttpResponse(CANCEL_UNCONFIRMED, status=403)
    if decision is None or not decision.allowed:
        _audit_cancel_refusal(run, login, CANCEL_NO_ACCESS)
        return HttpResponse(CANCEL_NO_ACCESS, status=403)
    if "cancel" not in run.capabilities:
        return HttpResponse("This strategy cannot be stopped once it has started.", status=409)
    sync.follow(run)  # it may have ended since the page was drawn
    if run.state not in sync.FOLLOWED:
        return HttpResponseRedirect(run.path)
    event = AuditEvent.objects.create(
        action=AuditEvent.CANCEL,
        login=login,
        project_key=run.project_key,
        strategy_key=run.strategy_key,
        run=run,
        pull_id=run.pull_id,
        repo=run.repo,
        number=run.number,
        inputs=run.inputs,
        detail="Asked to stop the run.",
    )
    try:
        execution.driver_for(run).cancel(run)
    except Exception:
        logger.exception("Could not cancel run %s", run.pk)
        event.detail = "Asked to stop the run. The backend did not accept it."
        event.save(update_fields=["detail"])
        run.save(update_fields=["driver_state"])
        context = _run_context(
            request,
            run,
            cancel_error="The request to stop this test could not be sent. It is still running. "
            "Try again in a moment.",
        )
        return render(request, "runs/run.html", context, status=502)
    run.cancelled_by_login = login
    run.cancelled_at = event.at
    run.save(update_fields=["cancelled_by_login", "cancelled_at", "driver_state"])
    sync.follow(run, 0)  # shows "Cancelled" at once where the backend already says so
    return HttpResponseRedirect(run.path)


@require_safe
@xframe_options_sameorigin
def run_report(request: HttpRequest, run_id: int) -> HttpResponse:
    """The stored report of a run, as a page that can do nothing: untrusted HTML from outside this
    service, framed only by this app's own run page."""
    run = get_object_or_404(TestRun, pk=run_id)
    name = results.report_name(run.pk)
    if run.report_key != name or not default_storage.exists(name):
        raise Http404("No report for this run.")
    with default_storage.open(name) as stored:
        data = stored.read()
    response = HttpResponse(data, content_type="text/html; charset=utf-8")
    response["Content-Security-Policy"] = REPORT_CSP
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private"
    return response


@require_safe
def run_list(request: HttpRequest) -> HttpResponse:
    """Every run, newest first, with filters. Opening the page checks a few active runs."""
    filters = listing.Filters.from_query(request.GET)
    runs = listing.apply(TestRun.objects.select_related("pull"), filters, request.user)
    page = Paginator(runs, listing.PAGE_SIZE).get_page(request.GET.get("page"))
    sync.follow_active(list(page.object_list), request)
    query = filters.query()
    return render(
        request,
        "runs/list.html",
        {
            "title": "Runs",
            "page": page,
            "runs": page.object_list,
            "filters": filters,
            "who_choices": listing.WHO_CHOICES,
            "state_choices": listing.STATE_CHOICES,
            "project_options": listing.project_options(),
            "query": "&".join(f"{k}={v}" for k, v in _encoded(query)),
            "repo_clash": repo_names.clashing(run.repo for run in page.object_list),
            "clear_url": request.path,
        },
    )


def _encoded(query: dict[str, str]):
    from urllib.parse import quote

    return [(key, quote(value, safe="")) for key, value in query.items()]
