"""Auto-run: an agentic review starts by itself for an open pull request whose changes touch a
high-tier file, in a project that asks for it ([projects.<key>.review] auto = true).

It runs at the end of the background pull request sync (pulls.background), in the one worker that
holds the sync's lease, so once per sync across the deployment. Each head commit is considered once:
a pull request whose head has no review row yet has its changed files read (one GitHub call) and
tiered; touching a high-tier file starts a review, otherwise a "skipped" row says why, and a person
can still ask for one on the page. It is bounded: at most LOOKS heads read and STARTS reviews
started per sync, and DAILY_LIMIT auto-run reviews per project a day. Auto-run reviews never post
on the pull request: that is a person's choice.
"""

import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from autofill import backends as model_backends
from github import GitHubUnavailable, NotFound, get_gateway
from pulls import discovery
from pulls.models import PullRequest
from registry import get_registry
from runs.models import AuditEvent
from runs.start import audit
from tasks.runner import QUEUED

from . import kit, runner
from .models import AUTO, SKIPPED, AgenticReview

logger = logging.getLogger(__name__)

LOOKS = 20
STARTS = 2
DAILY_LIMIT = 10
LOGIN = "osaid-review (auto-run)"
NO_HIGH = (
    "Auto-run skipped this commit: it changes no high-tier file. Anyone who may start this "
    "project's tests can still ask for a review."
)


def _started_today(project_key: str) -> int:
    since = timezone.now() - timedelta(hours=24)
    return (
        AgenticReview.objects.filter(project_key=project_key, trigger=AUTO, created_at__gt=since)
        .exclude(status=SKIPPED)
        .count()
    )


def consider(gateway=None) -> dict[str, int]:
    """One pass over the projects that auto-run. Returns what it did, for the log."""
    done = {"looked": 0, "started": 0, "skipped": 0}
    backend = model_backends.active()
    if not backend:
        return done
    gateway = gateway or get_gateway()
    for project in get_registry().projects:
        if not project.review.auto:
            continue
        names = [entry.repo.lower() for entry in discovery.project_repos(project)]
        pulls = (
            PullRequest.objects.select_related("repository")
            .filter(state="open")
            .exclude(head_sha="")
            .order_by("-updated_at")
        )
        budget = DAILY_LIMIT - _started_today(project.key)
        config = kit.preset(project.review.preset)
        for pr in pulls:
            if done["looked"] >= LOOKS:
                return done
            if pr.repo.lower() not in names:
                continue
            if AgenticReview.objects.filter(pull=pr, head_sha=pr.head_sha).exists():
                continue
            done["looked"] += 1
            try:
                files = gateway.pull_files(pr.repo, pr.number)
            except (GitHubUnavailable, NotFound):
                continue
            high = runner.touches_high(files.files, config)
            if high and (budget <= 0 or done["started"] >= STARTS):
                continue  # over a limit: considered again at a later sync
            wanted = high
            fields = {
                "repo": pr.repo,
                "number": pr.number,
                "project_key": project.key,
                "trigger": AUTO,
                "status": QUEUED if wanted else SKIPPED,
                "requested_login": LOGIN,
                "backend": backend,
                "model": model_backends.model_for(backend),
                "error": "" if wanted else NO_HIGH,
            }
            try:
                with transaction.atomic():
                    review = AgenticReview.objects.create(pull=pr, head_sha=pr.head_sha, **fields)
            except IntegrityError:
                continue  # a person asked meanwhile
            if wanted:
                budget -= 1
                done["started"] += 1
                audit(
                    AuditEvent.REVIEW,
                    LOGIN,
                    project_key=project.key,
                    pr=pr,
                    inputs={"head_sha": pr.head_sha, "trigger": AUTO},
                    detail=f"agentic review {review.pk}: a high-tier file changed",
                )
                runner.spawn(review)
            else:
                done["skipped"] += 1
    return done


def safely() -> None:
    """For the background sync: auto-run never breaks it."""
    try:
        done = consider()
    except Exception:
        logger.exception("agentic review auto-run failed")
        return
    if done["looked"]:
        logger.info(
            "agentic review auto-run: %d heads looked at, %d reviews started, %d skipped",
            done["looked"],
            done["started"],
            done["skipped"],
        )
