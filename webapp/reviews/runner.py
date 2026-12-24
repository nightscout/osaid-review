"""Running an agentic review: asking for one (a row, which the same background task code as
Autofill's starts when there is a place: tasks.runner), and the session itself (`run_review`,
which `manage.py task_run review <id>` or the worker calls).

A session, for the pull request's head commit:

1. reads the pull request and its changed files from GitHub, and downloads the code at the head
   (autofill.context.write_code: GitHub's tarball, unpacked into code/ and scrubbed of the files
   Claude Code would read as instructions or settings);
2. tiers the changed files with the kit's own rule (reviews.kit), by the project's preset, or by
   the repository's own .review/tiers.toml when it has one that the pull request does not change;
3. runs the kit's static checks on the changed files where the tools are installed (reviews.checks);
4. has the model review it in a fresh context, with the kit's review instructions and only the
   tools to read files (autofill.backends: the same claude command, flags, environment and model as
   Autofill), and labels each finding important, nit or pre-existing;
5. saves the review in the kit's record shape, with the human review pending; and, when the person
   asked for it and the project allows it, the app posts it on the pull request (reviews.comment).

The pull request's text and code are the author's: the model is told they are data, reads them
from files (never from its own arguments), and cannot run anything. Nothing here runs the code.
"""

import logging
import tomllib
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.utils import timezone

from autofill import backends as model_backends
from autofill import context as code_context
from github import GitHubUnavailable, NotFound, get_gateway
from registry import get_registry
from tasks import runner as tasks

from . import checks, ci, kit, prompt
from .models import AgenticReview

logger = logging.getLogger(__name__)

KIND = "review"
DAILY_LIMIT = 20  # reviews one person may ask for in 24 hours, as for autofills
STALE_AFTER = timedelta(
    seconds=model_backends.TIMEOUT_SECONDS + 4 * 180 + 300  # the model, four tools, downloads
)
STOPPED = "It stopped before it finished."
EXPLANATION_MAX = 6000
LABELS = ("important", "nit", "pre-existing")
OPEN = "open: for the author and a human reviewer"


class ReviewError(Exception):
    """The session failed, with a sentence of our own for the person, and what it had used."""

    def __init__(self, message: str, usage: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.usage = usage or {}


def work_dir(review_id: int) -> Path:
    return tasks.work_dir(KIND, review_id)


def spawn(review: AgenticReview) -> None:
    """Starts it, or leaves it waiting for a place (tasks.runner.submit)."""
    tasks.submit(review)


def expire_if_stale(review: AgenticReview) -> None:
    tasks.expire_if_stale(review, STALE_AFTER, STOPPED)


def next_available(user: Any):
    return tasks.next_available(AgenticReview, user, DAILY_LIMIT)


# ---------------------------------------------------------------- tiers


def tier_config(project_key: str, code: Path | None, changed_paths: set[str]) -> dict[str, Any]:
    """The repository's own .review/tiers.toml when the code has one the pull request leaves as it
    was (so it is the base's, not the author's), else the project's preset."""
    own = code / ".review" / "tiers.toml" if code is not None else None
    if own is not None and own.is_file() and ".review/tiers.toml" not in changed_paths:
        try:
            with open(own, "rb") as fh:
                config = tomllib.load(fh)
            config["_preset"] = "the repository's .review/tiers.toml"
            return config
        except (OSError, tomllib.TOMLDecodeError):
            pass
    try:
        name = get_registry().project(project_key).review.preset
    except KeyError:
        name = "default"
    return kit.preset(name)


def tier_files(files, config: dict[str, Any]) -> list[dict[str, Any]]:
    """[{path, status, tier, tier_reason}] for every changed file, by the kit's own rule."""
    tiered = []
    for change in files:
        tier, why = kit.tier_of(change.path, config)
        tiered.append(
            {"path": change.path, "status": change.status, "tier": tier, "tier_reason": why}
        )
    return tiered


def touches_high(files, config: dict[str, Any]) -> bool:
    return any(entry["tier"] == "high" for entry in tier_files(files, config))


# ---------------------------------------------------------------- the session


def _findings(given: Any) -> tuple[str, list[dict[str, Any]]]:
    """The model's answer, checked: a summary, and findings each with a known label."""
    if not isinstance(given, dict):
        raise ReviewError("The review came back in an unexpected shape.")
    summary = str(given.get("summary", "")).strip()[:2000]
    found = []
    for item in given.get("findings") or []:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        text = str(item.get("summary", "")).strip()
        if label not in LABELS or not text:
            continue
        line = item.get("line")
        found.append(
            {
                "label": label,
                "summary": text[:1500],
                "disposition": OPEN,
                "file": str(item.get("file", ""))[:300],
                "line": line if isinstance(line, int) and not isinstance(line, bool) else 0,
                "failure_scenario": str(item.get("failure_scenario", "")).strip()[:1500],
            }
        )
    order = {label: n for n, label in enumerate(LABELS)}
    found.sort(key=lambda f: order[f["label"]])
    return summary, found[:50]


def _session(review: AgenticReview, trace: tasks.RowTrace) -> None:
    try:
        project = get_registry().project(review.project_key)
    except KeyError:
        raise ReviewError("This project no longer exists.") from None
    try:
        backend = model_backends.get(review.backend)
    except model_backends.AutofillError as error:
        raise ReviewError(str(error)) from None
    work = work_dir(review.pk)
    work.mkdir(parents=True, exist_ok=True)
    gateway = get_gateway()
    trace.add({"kind": "prep", "text": "Reading the pull request"})
    try:
        detail = gateway.get_pull_detail(review.repo, review.number)
        if detail.info.head_sha != review.head_sha:
            raise ReviewError(
                "The pull request was pushed to after this review was asked for. "
                "Ask again to review its new head."
            )
        files = gateway.pull_files(review.repo, review.number)
    except GitHubUnavailable:
        raise ReviewError("GitHub could not be reached to read the pull request.") from None
    except NotFound:
        raise ReviewError("GitHub would not show this pull request.") from None
    code = None
    if backend.needs_code:
        trace.add({"kind": "prep", "text": "Downloading the code"})
        try:
            code_context.write_code(
                work,
                gateway,
                repo=review.repo,
                head_repo=detail.info.head_repo or "",
                sha=review.head_sha,
            )
        except code_context.ContextError as error:
            raise ReviewError(str(error)) from None
        except GitHubUnavailable:
            raise ReviewError("GitHub could not be reached to read the code.") from None
        code = work / "code"
    try:
        config = tier_config(review.project_key, code, {c.path for c in files.files})
        tiered = tier_files(files.files, config)
    except kit.KitMissing as error:
        raise ReviewError(f"It could not be reviewed: {error}.") from None
    top = kit.highest([t["tier"] for t in tiered])
    trace.add(
        {
            "kind": "prep",
            "text": f"Tiered {len(tiered)} changed file{'s' if len(tiered) != 1 else ''} with "
            f"{config.get('_preset', 'the preset')}: {top or 'all exempt'}",
        }
    )
    if code is not None:
        trace.add({"kind": "prep", "text": "Running the kit's static checks"})
        tiers_file = work / "tiers.toml"
        tiers_file.write_text(prompt.exempt_toml(config), encoding="utf-8")
        found_checks = checks.run_all(work, code, list(files.files), tiers_file)
    else:
        found_checks = [
            {"name": name, "result": checks.NOT_RUN, "detail": "the offline stand-in reads no code"}
            for name in (
                "lint (new findings)",
                "secrets (trufflehog)",
                "semgrep (kit rules)",
                "vulnerabilities (trivy)",
            )
        ]
    ran = ", ".join(f"{c['name'].split(' ')[0]} {c['result']}" for c in found_checks[:4])
    trace.add({"kind": "prep", "text": f"Static checks: {ran}"})
    # the tests: never run here, but what the pull request's own CI says at this commit
    tests = ci.entry(gateway, review.repo, review.head_sha, timezone.now())
    found_checks.append(tests)
    trace.add({"kind": "prep", "text": f"CI checks at the head: {tests['result']}"})
    prompt.write_context(work, detail, files, tiered, found_checks, code, project.name)
    (work / "context" / "ci.md").write_text(ci.markdown(tests), encoding="utf-8")
    try:
        instructions = kit.review_instructions()
    except kit.KitMissing as error:
        raise ReviewError(f"It could not be reviewed: {error}.") from None
    job = model_backends.Job(
        work=work,
        schema=prompt.SCHEMA,
        system_prompt=prompt.system_prompt(project.name, instructions),
        first_message=prompt.first_message(review.repo, review.number, review.head_sha),
        model=review.model,
        title=detail.info.title,
        defaults={},
        instructions="",
        changed_files=tuple(c.path for c in files.files),
    )
    runner = prompt.stand_in() if backend.key == model_backends.FAKE else backend
    try:
        given, usage = runner.run(job, trace)
    except model_backends.AutofillError as error:
        raise ReviewError(str(error), error.usage) from None
    summary, findings = _findings(given)
    now = timezone.now()
    record = {
        "id": f"{now:%Y%m%d-%H%M%S}-{review.head_sha[:7]}",
        "created": now.isoformat(timespec="seconds"),
        "branch": detail.info.head_ref,
        "parent": review.head_sha,
        "scope": f"pull request {review.repo}#{review.number} at {review.head_sha[:10]}",
        "tier": top or "low",
        "author": f"{detail.info.author_login} (the pull request's author)",
        "reviewer": f"osaid-review agentic review ({review.model}, fresh context)",
        "files": [
            {
                "path": t["path"],
                "blob": _blob(code, t),
                "tier": t["tier"],
                "tier_reason": t["tier_reason"],
            }
            for t in tiered
            if t["tier"]
        ],
        "explanation": _explanation(detail.info.title, detail.info.body),
        "checks": found_checks,
        "findings": findings,
        "way_back": None,
        "human_review": {"status": "pending"},
        "repo": review.repo,
        "source": "osaid-review agentic review: automated, not a human review",
        "preset": config.get("_preset", ""),
        "summary": summary,
    }
    tasks.finish(
        review,
        tasks.SUCCEEDED,
        record=record,
        tier=record["tier"],
        usage=usage,
        error="",
    )


def _blob(code: Path | None, tiered: dict[str, Any]) -> str:
    if tiered["status"] == "removed":
        return "deleted"
    path = code / tiered["path"] if code is not None else None
    if path is None or not path.is_file() or path.is_symlink():
        return "(not read)"
    return checks.blob_of(path)


def _explanation(title: str, body: str) -> str:
    text = f"{title}\n\n{(body or '').strip() or '(no description)'}"
    return text[:EXPLANATION_MAX] + ("\n\n(cut short)" if len(text) > EXPLANATION_MAX else "")


def run_review(review_id: int) -> None:
    """Runs one queued review to its end. Does nothing for one that is not queued."""
    review = tasks.claim(AgenticReview, review_id, "pull__repository")
    if review is None:
        return
    with tasks.holding(review):
        trace = tasks.RowTrace(review)
        try:
            _session(review, trace)
        except tasks.Lost:
            raise
        except ReviewError as error:
            trace.add({"kind": "error", "text": str(error)})
            tasks.finish(review, tasks.FAILED, error=str(error)[:500], usage=error.usage)
            return
        except Exception as error:
            # the type only: a message may carry the pull request's content
            logger.exception("agentic review %s failed: %s", review_id, type(error).__name__)
            tasks.finish(
                review,
                tasks.FAILED,
                error=f"Something went wrong ({type(error).__name__}). See the log.",
            )
            return
        # Only the session whose result was saved comes this far, so a retry cannot post it again
        review.refresh_from_db()
        if review.post_comment:
            from . import comment

            comment.post(review, review.page_url)
