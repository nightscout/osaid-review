"""Posting a finished review on its pull request, when the person who asked for it chose to and
the project allows it ([projects.<key>.review] comment = true). The app posts it, with the
GitHub App's installation on that repository; the reviewing model never has a token or a tool that
writes anywhere.

App A ("osaid-review") has Pull requests: Read-only today (docs/deployment.md), so GitHub refuses
the comment until the App is given Pull requests: Read and write (or Issues: Read and write) and
the installation accepts it. The refusal is saved on the review and shown; the review stands.
"""

import logging

from django.conf import settings

from github import GitHubUnavailable
from registry import get_registry
from runs.models import AuditEvent
from runs.start import audit

from .models import AgenticReview

logger = logging.getLogger(__name__)

BODY_MAX = 60_000
NOT_HERE = "Comments are posted only by the GitHub App, which this server does not sign in as."
NOT_INSTALLED = "The GitHub App is not installed on this repository, so it cannot comment there."
REFUSED = (
    "GitHub refused the comment: the GitHub App needs Pull requests: Read and write to comment."
)
UNREACHABLE = "GitHub could not be reached to post the comment."


def _quiet(text: str) -> str:
    """No @mentions (the text names files and repeats the model's words, which may hold one)."""
    return str(text).replace("@", "@​")


def body(review: AgenticReview, page_url: str) -> str:
    record = review.record or {}
    lines = [
        "### Agentic review by osaid-review",
        "",
        f"An automated review of `{review.head_sha[:10]}`, following os-aid-review-kit. "
        "**A human review is still pending**: this is advice, not an approval.",
        "",
        f"Tier: {record.get('tier', '?')}. Reviewer: {record.get('reviewer', '')}.",
        "",
        _quiet(record.get("summary", "")),
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
    ]
    for check in record.get("checks", []):
        lines.append(
            f"| {check.get('name', '')} | {check.get('result', '')} | "
            f"{_quiet(check.get('detail', ''))} |"
        )
    findings = record.get("findings", [])
    lines += ["", f"**Findings ({len(findings)})**", ""]
    for f in findings:
        where = f" `{_quiet(f['file'])}:{f.get('line') or ''}`" if f.get("file") else ""
        lines.append(f"- **{f['label']}**{where}: {_quiet(f['summary'])}")
    if not findings:
        lines.append("None reported.")
    if page_url:
        lines += ["", f"The whole review: {page_url}"]
    text = "\n".join(lines) + "\n"
    return text[:BODY_MAX]


def allowed(project_key: str) -> bool:
    try:
        return get_registry().project(project_key).review.comment
    except KeyError:
        return False


def post(review: AgenticReview, page_url: str = "") -> None:
    """Posts it once; saves the comment's address or why it could not be posted."""
    if review.comment_url or not review.post_comment or not allowed(review.project_key):
        return
    error = ""
    url = ""
    if getattr(settings, "LOCAL_MODE", None):
        error = NOT_HERE
    else:
        from github import apps

        try:
            app = apps.default_app()
            token = app.token_for_repo(review.repo)
            if not token:
                error = NOT_INSTALLED
            else:
                response = app._send(
                    "POST",
                    f"/repos/{review.repo}/issues/{int(review.number)}/comments",
                    token,
                    json={"body": body(review, page_url)},
                    raise_on_trouble=False,
                )
                if response.status_code == 201:
                    url = str(response.json().get("html_url", ""))[:500]
                elif response.status_code in (401, 403, 404):
                    error = REFUSED
                else:
                    error = f"GitHub answered {response.status_code} to the comment."
        except GitHubUnavailable:
            error = UNREACHABLE
        except Exception as problem:  # never lose the review over its comment
            logger.warning(
                "agentic review %s: comment failed: %s", review.pk, type(problem).__name__
            )
            error = "The comment could not be posted."
    AgenticReview.objects.filter(pk=review.pk).update(comment_url=url, comment_error=error)
    audit(
        AuditEvent.REVIEW_COMMENT,
        review.requested_login or "osaid-review",
        project_key=review.project_key,
        pr=review.pull,
        detail=url or error,
    )
