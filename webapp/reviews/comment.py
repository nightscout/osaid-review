"""Posting a finished review on its pull request, when the person who asked for it chose to and
the project allows it ([projects.<key>.review] comment = true). The bot GitHub App posts it
(github/commenter.py), with its installation on that repository; the reviewing model never has a
token or a tool that writes anywhere. The refusal, if GitHub refuses, is saved on the review and
shown; the review stands.
"""

from github import commenter
from registry import get_registry
from runs.models import AuditEvent
from runs.start import audit

from .models import AgenticReview

BODY_MAX = 60_000
NOT_HERE = commenter.NOT_HERE
NO_BOT = commenter.NO_BOT
NOT_INSTALLED = commenter.NOT_INSTALLED
REFUSED = commenter.REFUSED
UNREACHABLE = commenter.UNREACHABLE

_quiet = commenter.quiet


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
    posted = commenter.post(review.repo, review.number, body(review, page_url))
    AgenticReview.objects.filter(pk=review.pk).update(
        comment_url=posted.url, comment_error=posted.error
    )
    audit(
        AuditEvent.REVIEW_COMMENT,
        review.requested_login or "osaid-review",
        project_key=review.project_key,
        pr=review.pull,
        detail=posted.url or posted.error,
    )
