"""The record's tests entry: the pull request's own CI at the reviewed head commit, as GitHub
reported it when the review ran (check runs and commit statuses, read as the CI checks tab reads
them).

Agentic review never runs the pull request's code, its tests included; what it records instead is
what the project's CI said: passed, failed, pending, or none (no checks on the commit), with the
counts and the failing or pending checks by name and link. The model gets the same summary as
data (context/ci.md), so its review can mention a failing test.
"""

from datetime import datetime
from typing import Any

from github import GitHubUnavailable, NotFound
from pulls.checks import FAILED, RUNNING, summarise

NAME = "tests (CI checks)"
PASSED_WORD, FAILED_WORD, PENDING_WORD, NONE_WORD, UNKNOWN_WORD = (
    "passed",
    "failed",
    "pending",
    "none",
    "unknown",
)
LISTED_MAX = 20


def entry(gateway, repo: str, sha: str, when: datetime) -> dict[str, Any]:
    """The checks entry, in the kit's shape (name, result, detail) with the counts and the checks
    that failed or are pending."""
    as_of = when.strftime("%Y-%m-%d %H:%M UTC")
    try:
        summary = summarise(gateway.commit_checks(repo, sha))
    except (GitHubUnavailable, NotFound):
        return {
            "name": NAME,
            "result": UNKNOWN_WORD,
            "detail": f"GitHub's checks for {sha[:7]} could not be read ({as_of})",
            "as_of": as_of,
        }
    counts = {
        "passed": summary.passed,
        "failed": summary.failed,
        "pending": summary.running,
        "skipped": summary.skipped,
    }
    if summary.failed:
        result = FAILED_WORD
    elif summary.running:
        result = PENDING_WORD
    elif summary.items:
        result = PASSED_WORD
    else:
        result = NONE_WORD
    listed = [
        {
            "name": item.full_name[:200],
            "outcome": {FAILED: FAILED_WORD, RUNNING: PENDING_WORD}[item.outcome],
            "url": item.github_url,
        }
        for item in summary.items
        if item.outcome in (FAILED, RUNNING)
    ][:LISTED_MAX]
    if summary.items:
        said = ", ".join(f"{n} {word}" for word, n in counts.items() if n)
        detail = f"{said} at {sha[:7]}, as of {as_of}"
        names = [c["name"] for c in listed if c["outcome"] == FAILED_WORD]
        if names:
            detail += "; failing: " + ", ".join(names)
    else:
        detail = f"no CI checks on {sha[:7]}, as of {as_of}"
    return {
        "name": NAME,
        "result": result,
        "detail": detail[:200].replace("|", "/"),
        "counts": counts,
        "ci": listed,
        "as_of": as_of,
    }


def markdown(found: dict[str, Any]) -> str:
    """context/ci.md: the same, for the model to read as data."""
    lines = [
        "# The pull request's CI at the reviewed commit",
        "",
        "What the project's own CI reported on GitHub when this review began. Nothing was run "
        "here. A failing or pending check is worth mentioning where the change could be why.",
        "",
        f"Result: {found['result']}. {found['detail']}",
        "",
    ]
    for item in found.get("ci", []):
        lines.append(f"- {item['outcome']}: {item['name']} {item['url']}".rstrip())
    return "\n".join(lines) + "\n"
