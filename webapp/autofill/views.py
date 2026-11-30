"""Asking for an autofill, and its page.

The Autofill button POSTs here (with CSRF): the request is checked as the tab drew it (the pull
request open, the test set up for autofill on this server, the person able to start it, their
daily limit), then a row is made, the session starts in the background, and the browser goes to
the autofill's page. A person who already has one pending for the same test of the same commit
goes to that one instead.

The page is its owner's alone (anyone else gets a 404). While the session runs it says so, with
what the agent has been doing, and reloads itself every few seconds (a meta refresh: no script).
Once done it shows the strategy's form filled in with the values the form accepted and the
agent's reason under each, to check and start through the usual confirm step; or why it failed.
"""

import socket

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_POST, require_safe

from github import GitHubUnavailable, get_gateway
from pulls import lookup
from pulls.pr_views import render_pull, render_test_form
from runs.forms import as_sent
from runs.pageforms import Bound

from . import backends, offer, runner
from .models import FAILED, SUCCEEDED, Autofill

UNREACHABLE = "GitHub could not be reached just now, so nothing was started. Try again in a moment."


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


@require_POST
def start(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    post = request.POST
    project_key = str(post.get("project", ""))[:64]
    strategy_key = str(post.get("strategy", ""))[:64]
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=True)
        if pr.saved_copy:  # the agent would read GitHub at once, and could not
            return render_pull(
                request, pr, resolution, context_project=project_key, error=UNREACHABLE, status=503
            )
        refused = offer.refusal(request, pr, resolution, project_key, strategy_key)
        if refused:
            return render_pull(
                request, pr, resolution, context_project=project_key, error=refused, status=403
            )
        pending = runner.pending_like(request.user, pr.pk, project_key, strategy_key, pr.head_sha)
        if pending is not None:
            return HttpResponseRedirect(escape_uri_path(pending.path))
        used_up = offer.used_up(request.user)
        if used_up:
            return render_pull(
                request, pr, resolution, context_project=project_key, error=used_up, status=429
            )
    except GitHubUnavailable:
        return _unavailable(request)
    member = resolution.member(project_key)
    backend = backends.active()
    autofill = Autofill.objects.create(
        pull=pr,
        project_key=project_key,
        strategy_key=strategy_key,
        repo=pr.repo,
        number=pr.number,
        head_sha=pr.head_sha,
        role=member.role,
        form_repo=member.counts_as,
        requested_by=request.user,
        requested_login=request.user.get_username(),
        backend=backend,
        model=backends.model_for(backend),
        host=socket.gethostname(),
    )
    runner.spawn(autofill)
    return HttpResponseRedirect(escape_uri_path(autofill.path))


@require_safe
def page(
    request: HttpRequest, owner: str, repo: str, number: str, autofill_id: int
) -> HttpResponse:
    autofill = get_object_or_404(
        Autofill.objects.select_related("pull__repository"),
        pk=autofill_id,
        requested_by_id=request.user.pk,
    )
    if autofill.pull.number != int(number):
        raise Http404("No such autofill.")
    if request.path != autofill.path:  # the repository has another name now
        return HttpResponseRedirect(escape_uri_path(autofill.path))
    runner.expire_if_stale(autofill)
    try:
        resolution, pr = lookup.find(*autofill.pull.repo.split("/"), int(number), get_gateway())
    except GitHubUnavailable:
        return _unavailable(request)
    succeeded = autofill.status == SUCCEEDED
    response = render_test_form(
        request,
        pr,
        resolution,
        project_key=autofill.project_key,
        strategy_key=autofill.strategy_key,
        bound=Bound(
            f"{autofill.project_key}/{autofill.strategy_key}",
            as_sent(autofill.values),
            show_errors=False,
        )
        if succeeded
        else None,
        autofill=autofill,
        form=succeeded,
        status=200,
    )
    if autofill.status != FAILED:
        response["Cache-Control"] = "private, no-store"
    return response
