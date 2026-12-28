"""The public pages of a test run and of an agentic review: its details
and nothing else, for anyone who has the address.

No sign-in, no controls and no navigation. It shows what is saved and asks nobody anything, so
opening it costs GitHub nothing. A run anyone may not see (publicruns.access) is the 404 an unknown
address gets. Search engines are told to keep out, and links from it carry no address back.
"""

from collections.abc import Callable
from functools import wraps

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_safe

from registry import get_registry
from reviews import present
from reviews.models import AgenticReview
from runs import progress, results
from runs.models import COMPLETED, TestRun
from runs.views import report_response

from .access import is_public


def _kept_quiet(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    @wraps(view)
    def answer(*args, **kwargs) -> HttpResponse:
        response = view(*args, **kwargs)
        response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response["Referrer-Policy"] = "no-referrer"
        response["Cache-Control"] = "private, no-store"
        return response

    return answer


def _find(model: type[TestRun] | type[AgenticReview], run_uuid: str):
    run = model.objects.select_related("pull__repository").filter(run_uuid=run_uuid).first()
    if run is None or not is_public(run):
        raise Http404("No such run.")
    return run


def _shows_report(run: TestRun) -> bool:
    """Whether what the test's own repository holds of the run, its report and log, is public."""
    try:
        return get_registry().project(run.project_key).status_comments.report
    except KeyError:
        return False


def _shown(review: AgenticReview) -> dict:
    shown = present.page(review, "")
    for check in shown["checks"]:
        check["detail"] = present.detail_for_anyone(check)
    return shown


@require_safe
@_kept_quiet
def review(request: HttpRequest, run_uuid: str) -> HttpResponse:
    found = _find(AgenticReview, run_uuid)
    context = {
        "run": found,
        "pr": found.pull,
        "name": "Agentic review",
        "shown": _shown(found) if found.record else None,
    }
    return render(request, "public/review.html", context)


@require_safe
@_kept_quiet
def run(request: HttpRequest, run_uuid: str) -> HttpResponse:
    found = _find(TestRun, run_uuid)
    context = {"run": found, "pr": found.pull, "name": found.full_name}
    open_report = _shows_report(found)
    context |= {
        "provides": found.provides,
        "steps": progress.step_rows(found) if "steps" in found.capabilities else [],
        "waiting": progress.status_line(found),
        "stopped": progress.stopped_text(found) if found.state == COMPLETED else "",
        "tested": results.tested_commit(found),
        "log_url": found.safe_external_url if open_report else "",
        "report": open_report and bool(found.report_key),
    }
    return render(request, "public/run.html", context)


@require_safe
@xframe_options_sameorigin
@_kept_quiet
def report(request: HttpRequest, run_uuid: str) -> HttpResponse:
    found = _find(TestRun, run_uuid)
    if not _shows_report(found):
        raise Http404("No report for this run.")
    return report_response(found)
