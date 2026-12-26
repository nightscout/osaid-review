"""A run's public page: its details and nothing else, for anyone who has the address.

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
from runs.views import _stopped_text, report_response

from . import line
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


def _find(run_uuid: str):
    for model in (TestRun, AgenticReview):
        run = model.objects.select_related("pull__repository").filter(run_uuid=run_uuid).first()
        if run is not None and is_public(run):
            return run
    raise Http404("No such run.")


def _shows_report(run: TestRun) -> bool:
    """Whether what the test's own repository holds of the run, its report and log, is public."""
    try:
        return get_registry().project(run.project_key).status_lines.report
    except KeyError:
        return False


def _shown(review: AgenticReview) -> dict:
    shown = present.page(review, "")
    for check in shown["checks"]:
        # a tool that broke may have said why in its own words, about this server
        if check["state"] == "bad" and not check["found"] and not check["ci"]:
            check["detail"] = "It did not pass, and named nothing."
    return shown


@require_safe
@_kept_quiet
def run(request: HttpRequest, run_uuid: str) -> HttpResponse:
    found = _find(run_uuid)
    context = {"run": found, "pr": found.pull, "name": line.name(found)}
    if isinstance(found, AgenticReview):
        context["shown"] = _shown(found) if found.record else None
        return render(request, "public/review.html", context)
    open_report = _shows_report(found)
    context |= {
        "provides": found.provides,
        "steps": progress.step_rows(found) if "steps" in found.capabilities else [],
        "waiting": progress.status_line(found),
        "stopped": _stopped_text(found) if found.state == COMPLETED else "",
        "tested": results.tested_commit(found),
        "log_url": found.safe_external_url if open_report else "",
        "report": open_report and bool(found.report_key),
    }
    return render(request, "public/run.html", context)


@require_safe
@xframe_options_sameorigin
@_kept_quiet
def report(request: HttpRequest, run_uuid: str) -> HttpResponse:
    found = _find(run_uuid)
    if not isinstance(found, TestRun) or not _shows_report(found):
        raise Http404("No report for this run.")
    return report_response(found)
