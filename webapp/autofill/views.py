"""Asking for an autofill, and its page.

The Autofill button POSTs here (with CSRF): the request is checked as the tab drew it (the pull
request open, the test set up for autofill on this server, the person able to start it, their
daily limit), then a row is made, the session starts in the background, and the browser goes to
the autofill's page. A person who already has one pending for the same test of the same commit
goes to that one instead. The checks and the start are autofill.ask's, which the API uses too.

The page is its owner's alone (anyone else gets a 404). While the session runs it says so, with
what the agent has been doing, kept up to date by followSession in app.js; without script the page
reloads itself.
Once done it shows the strategy's form filled in with the values the form accepted and the
agent's reason under each, to check and start through the usual confirm step; or why it failed.
"""

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_POST, require_safe

from github import GitHubUnavailable, get_gateway
from pulls import lookup
from pulls.pr_views import render_pull, render_test_form
from runs.forms import as_sent
from runs.pageforms import Bound

from . import ask, runner
from .models import FAILED, SUCCEEDED, Autofill


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


@require_POST
def start(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The Autofill button. The checks and the start are autofill.ask's, which the API asks too;
    this draws what came of them: the autofill's page (a new one, or the pending one like it), or
    the tab again with the reason."""
    project_key = str(request.POST.get("project", ""))[:64]
    strategy_key = str(request.POST.get("strategy", ""))[:64]
    try:
        asked = ask.ask(request, owner, repo, int(number), project_key, strategy_key)
    except GitHubUnavailable:
        return _unavailable(request)
    if asked.outcome == ask.REFUSED:
        return render_pull(
            request,
            asked.pr,
            asked.resolution,
            context_project=project_key,
            error=asked.message,
            status=asked.status,
        )
    return HttpResponseRedirect(escape_uri_path(asked.autofill.path))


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
