"""Starting a test (the confirm step, then the start) and the page of a run.

Both steps are POST with CSRF, and both check everything again from the registry and the saved
pull request: the confirm page is only a restatement, never an authority.
"""

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from github import GitHubUnavailable, get_gateway
from pulls import lookup, text
from pulls.views import render_pull
from runs.pageforms import Bound

from . import execution
from .models import TestRun
from .start import (
    InvalidValues,
    Prepared,
    Refused,
    audit,
    check_limits,
    prepare,
    start_run,
)

HEAD_NOTE = (
    "The run tests whatever the pull request's head is when a machine picks it up. If commits "
    "are pushed before then, those are tested and the result page says so."
)


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


def _selected(post) -> str:
    return f"{post.get('project', '')}/{post.get('strategy', '')}"


def _request_values(post) -> dict:
    """What the person sent, as far as it can be stated without a valid form: for the audit
    entry of a refusal."""
    return {key[:64]: value[:200] for key, value in post.items() if key.startswith("f_")}


def _audit_refusal(request: HttpRequest, pr, post, detail: str) -> None:
    audit(
        "start_refused",
        request.user.get_username(),
        project_key=post.get("project", "")[:64],
        strategy_key=post.get("strategy", "")[:64],
        pr=pr,
        inputs=_request_values(post),
        detail=detail,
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
        f"This pull request comes from {' and '.join(reasons)}.",
        "The test builds and runs that person's code on the machines named below. "
        "Read the changes on GitHub before you continue.",
    )


def _confirm_page(
    request: HttpRequest, prepared: Prepared, *, refusal: Refused | None = None, status: int = 200
) -> HttpResponse:
    pr, strategy, form = prepared.pr, prepared.strategy, prepared.form
    live = execution.runs_for_real()
    least, most = strategy.typical_minutes
    return render(
        request,
        "runs/confirm.html",
        {
            "title": "Start this test?",
            "pr": pr,
            "project": prepared.project,
            "strategy": strategy,
            "resolution": prepared.resolution,
            "warning": _warning(prepared),
            "options": form.options(),
            "instructions": form.instructions(),
            "carried": form.carried(),
            "pushed": text.ago(pr.updated_at),
            "takes": f"Usually {least} to {most} minutes.",
            "head_note": HEAD_NOTE,
            "refusal": refusal,
            "show_outcome": execution.offers_outcome(strategy.driver),
            "outcome_label": execution.OUTCOME_LABEL,
            "outcome_choices": execution.OUTCOME_CHOICES,
            "live_runs": live,
            "token_account": execution.token_account() if live else None,
            "back_url": f"{pr.path}test/",
            "start_url": f"{pr.path}test/start/",
        },
        status=status,
    )


def _refused_page(request, pr, resolution, post, refused: Refused) -> HttpResponse:
    """Back to the pull request page with the form as it was and the reason a start was refused.
    A limit is stated by the form itself, which is drawn from the current counts."""
    return render_pull(
        request,
        pr,
        resolution,
        context_project=post.get("project", ""),
        selected=_selected(post),
        bound=Bound(_selected(post), post),
        error="" if refused.status == 429 else refused.message,
        status=refused.status,
    )


def _invalid_page(request, pr, resolution, post) -> HttpResponse:
    return render_pull(
        request,
        pr,
        resolution,
        context_project=post.get("project", ""),
        selected=_selected(post),
        bound=Bound(_selected(post), post),
    )


@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """POST of the form: check it and show what would run. Starts nothing. A GET goes back to the
    pull request page. "Back" (a POST with `back`) shows the form again with every choice."""
    if request.method != "POST":
        return HttpResponseRedirect(f"/pr/{owner}/{repo}/{int(number)}/")
    post = request.POST
    back = "back" in post
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=not back)
        if back:
            return render_pull(
                request,
                pr,
                resolution,
                context_project=post.get("project", ""),
                selected=_selected(post),
                bound=Bound(_selected(post), post, show_errors=False),
            )
        try:
            prepared = prepare(request, resolution, pr, post)
        except Refused as refused:
            _audit_refusal(request, pr, post, refused.message)
            return _refused_page(request, pr, resolution, post, refused)
        except InvalidValues:
            return _invalid_page(request, pr, resolution, post)
        try:
            check_limits(request.user, prepared)
        except Refused as refused:
            if refused.duplicate is not None:
                return _confirm_page(request, prepared, refusal=refused, status=refused.status)
            return _refused_page(request, pr, resolution, post, refused)
    except GitHubUnavailable:
        return _unavailable(request)
    return _confirm_page(request, prepared)


@require_POST
def start(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """POST of the confirm page: check everything again, then start the run and open its page."""
    post = request.POST
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=True)
        try:
            prepared = prepare(request, resolution, pr, post)
        except Refused as refused:
            _audit_refusal(request, pr, post, refused.message)
            return _refused_page(request, pr, resolution, post, refused)
        except InvalidValues as invalid:
            errors = "; ".join(
                f"{name}: {' '.join(messages)}" for name, messages in invalid.form.errors.items()
            )
            _audit_refusal(request, pr, post, f"The values do not fit the form. {errors}")
            return _invalid_page(request, pr, resolution, post)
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


@require_safe
def run_page(request: HttpRequest, run_id: int) -> HttpResponse:
    """One run: what it is, where it has got to, and exactly what was asked."""
    run = get_object_or_404(TestRun.objects.select_related("pull"), pk=run_id)
    if run is None:
        raise Http404
    return render(
        request,
        "runs/run.html",
        {
            "title": f"Test of {run.repo} #{run.number}",
            "run": run,
            "pr_url": f"{run.pull.path}?project={run.project_key}",
            "local_note": execution.LOCAL_MODE_NOTES.get(run.local_mode, run.local_mode),
            "ago": text.ago(run.created_at),
        },
    )
