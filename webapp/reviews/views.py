"""The pull request's Agentic review tab, asking for a review, and a review's record as the kit
writes one.

The tab shows the head commit's review (waiting, failed, skipped or done), the reviews of earlier
heads, and the button. Everyone past the sign-in gate may read reviews, as they may read runs; the
button is for people who may start the project's tests (reviews.offer). While a review runs the
page keeps its progress up to date (followSession in app.js); without script it reloads itself.
"""

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_http_methods, require_safe

from accounts import repo_access
from github import GitHubUnavailable, get_gateway
from publicruns import autocomment
from publicruns.access import is_public
from pulls import lookup
from pulls.pr_views import _context_project, base_context, follows_renames, rail_context
from pulls.prdata import PullData

from . import comment, kit, offer, plan, present
from .models import AgenticReview


def _unavailable(request: HttpRequest) -> HttpResponse:
    return render(request, "pulls/unavailable.html", {"title": "Pull request"}, status=503)


def _page(request: HttpRequest, pr, resolution, *, error: str = "", status: int = 200):
    context_key = _context_project(request, resolution)
    project_key = offer.project_for(resolution, context_key)
    current = offer.existing(pr)
    earlier = AgenticReview.objects.filter(pull=pr).exclude(head_sha=pr.head_sha)
    earlier = list(
        repo_access.for_request(request)
        .visible(earlier, project="project_key")
        .order_by("-created_at")
    )
    refused = offer.refusal(request, pr, resolution, project_key)
    data = PullData(pr)
    context = base_context(request, pr, resolution, data, "review", context_project=context_key)
    context.update(
        {
            "title": f"Agentic review: {pr.title}",
            # the same side rail as the Overview and Agentic tests tabs
            **rail_context(request, pr, data, context),
            "review": current,
            "shown": present.page(current, pr.path) if current and current.record else None,
            "public": bool(current and current.record) and is_public(current),
            # what a review of this head does, until there is one to show
            "plan": None
            if current and current.record
            else plan.build(project_key, data.files(), context["head_checks"]),
            "earlier": earlier,
            "project_key": project_key,
            "can_request": not refused,
            "refused": refused,
            "blocked": offer.used_up(request.user) if not refused else "",
            "comment_allowed": comment.allowed(project_key),
            "status_comment": not refused and autocomment.offered(pr, project_key),
            "error": error,
        }
    )
    response = render(request, "pulls/pr_review.html", context, status=status)
    if current is not None and current.is_pending:
        response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@follows_renames
def review(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    gateway = get_gateway()
    try:
        if request.method == "POST":
            # the head as GitHub has it now, so the review is of what is there
            resolution, pr = lookup.find(owner, repo, int(number), gateway, force=True)
            asked = offer.request(
                request,
                pr,
                resolution,
                str(request.POST.get("project", ""))[:64],
                post_comment=request.POST.get("post_comment") == "on",
            )
            if asked.error:
                return _page(request, pr, resolution, error=asked.error, status=asked.status)
            return HttpResponseRedirect(escape_uri_path(f"{pr.path}review/"))
        resolution, pr = lookup.find(owner, repo, int(number), gateway, follow_renames=True)
        return _page(request, pr, resolution)
    except GitHubUnavailable:
        return _unavailable(request)


@require_safe
def record(request: HttpRequest, owner: str, repo: str, number: str, review_id: int):
    """The review as the kit writes a record: Markdown around its JSON block."""
    found = get_object_or_404(AgenticReview.objects.select_related("pull"), pk=review_id)
    if found.pull.number != int(number) or found.repo.lower() != f"{owner}/{repo}".lower():
        raise Http404("No such review.")
    if not found.record:
        raise Http404("This review has no record.")
    try:
        text = kit.render(found.record)
    except kit.KitMissing:
        raise Http404("The review kit is not on this server.") from None
    response = HttpResponse(text, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = f'inline; filename="{found.record.get("id", "review")}.md"'
    return response
