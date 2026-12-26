"""What the bot's comment about a review says (`body`), and posting it when the person who asked for
the review ticked that box and the project allows it ([projects.<key>.review] comment = true). Where
the bot comments on every review that ends (publicruns.autocomment), there is no box, and this posts
nothing.

The bot GitHub App posts it (github/commenter.py), with its installation on that repository; the
reviewing model never has a token or a tool that writes anywhere. The refusal, if GitHub refuses, is
saved on the review and shown; the review stands.
"""

from github import commenter
from publicruns import layout
from registry import get_registry
from runs.models import AuditEvent
from runs.start import audit
from tasks.runner import FAILED

from . import present
from .models import AgenticReview

NOT_HERE = commenter.NOT_HERE
NO_BOT = commenter.NO_BOT
NOT_INSTALLED = commenter.NOT_INSTALLED
REFUSED = commenter.REFUSED
UNREACHABLE = commenter.UNREACHABLE

_quiet = commenter.quiet


def _counted(count: int, one: str, many: str) -> str:
    return f"one {one}" if count == 1 else f"{count} {many}"


def _found(review: AgenticReview) -> str:
    """ "There were 4 important findings and one nit:", for the findings to follow."""
    kinds = (
        (review.important, "important finding", "important findings"),
        (review.nits, "nit", "nits"),
        (review.pre_existing, "pre-existing issue", "pre-existing issues"),
    )
    parts = [_counted(count, one, many) for count, one, many in kinds if count]
    if not parts:
        return "There were no findings."
    total = sum(count for count, _, _ in kinds)
    listed = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
    return f"There {'was' if total == 1 else 'were'} {listed}:"


def _one_line(text) -> str:
    return _quiet(" ".join(str(text or "").split()))


def _finding(found: dict) -> str:
    where = ""
    if found.get("file"):
        line = f":{found['line']}" if found.get("line") else ""
        where = f" `{_one_line(found['file']).replace('`', '')}{line}`"
    label = str(found.get("label") or "").capitalize()
    return f"- **{label}**{where}: {_one_line(found.get('summary'))}"


def body(review: AgenticReview, page_url: str) -> str:
    who = layout.mention(review.requested_login)
    headline = f"{who} triggered an agentic review of this PR."
    link = f" [The whole review]({page_url})." if page_url else ""
    about = f"An automated review of {review.head_sha}"
    if review.status == FAILED:
        details = "The review failed before it found anything. It can be asked for again."
        return layout.comment(review.run_uuid, f"{headline} It failed.", details, f"{about}.{link}")
    record = review.record or {}
    order = present.LABEL_ORDER
    findings = sorted(review.findings, key=lambda f: order.get(str(f.get("label")), 3))
    details = ["\n".join(_finding(found) for found in findings)] if findings else []
    if record.get("summary"):
        details.append(_quiet(record["summary"]))
    checks = [
        f"| {_one_line(check.get('name'))} | {_one_line(check.get('result'))} | "
        f"{_one_line(present.detail_for_anyone(check))} |"
        for check in record.get("checks", [])
    ]
    if checks:
        details.append("\n".join(["| Check | Result | Detail |", "|---|---|---|", *checks]))
    closing = (
        f"{about}, following os-aid-review-kit. Tier: {record.get('tier', '?')}. "
        f"**A human review is still pending**: this is advice, not an approval.{link}"
    )
    text = "\n\n".join(details)
    return layout.comment(review.run_uuid, f"{headline} {_found(review)}", text, closing)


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
