"""An agentic review: the app's automated review of one pull request's head commit, following the
os-aid-review-kit copy in this repository (docs/agentic-review.md).

One row per pull request and head commit, whoever asked first (a person's button, or the project's
auto-run). Its state is a background task's (tasks.runner): queued, running, then succeeded or
failed, or skipped (auto-run looked and found no high-tier file; a person may still ask). The
review itself is `record`, in the kit's record shape (kit/review.py `render`): the files with their
tiers, the static checks, the findings labelled important, nit or pre-existing, and a human review
that is always pending here: the app never signs one off.
"""

from django.conf import settings
from django.db import models

from publicruns.fields import PublicRun
from tasks import runner as tasks
from tasks.runner import FAILED, PENDING, QUEUED, RUNNING, SUCCEEDED

SKIPPED = "skipped"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED, SKIPPED)

BUTTON = "button"
AUTO = "auto"


class AgenticReview(PublicRun):
    public_prefix = "/public/reviews/"

    pull = models.ForeignKey(
        "pulls.PullRequest", on_delete=models.CASCADE, related_name="agentic_reviews"
    )
    repo = models.CharField(max_length=200)
    number = models.PositiveIntegerField()
    head_sha = models.CharField(max_length=64)
    # The project whose tier preset and settings it went by, and what started it
    project_key = models.CharField(max_length=64)
    trigger = models.CharField(max_length=16, default=BUTTON)
    status = models.CharField(max_length=16, default=QUEUED)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="agentic_reviews",
    )
    requested_login = models.CharField(max_length=200, blank=True, default="")
    backend = models.CharField(max_length=16, default="")
    model = models.CharField(max_length=100, default="")
    # The process that runs it, and where
    pid = models.PositiveIntegerField(null=True, blank=True)
    host = models.CharField(max_length=200, blank=True, default="")
    # The queue's (tasks.runner): the times it was started, and until when its session holds it.
    # Empty while queued: it waits for a worker
    attempts = models.PositiveSmallIntegerField(default=0, db_default=0)
    lease_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    trace = models.JSONField(default=list)
    usage = models.JSONField(default=dict)
    # The review, in the kit's record shape; {} until it succeeds
    record = models.JSONField(default=dict)
    tier = models.CharField(max_length=8, blank=True, default="")
    # A comment on the pull request: asked for by the person (only where the project allows it),
    # posted by the app's GitHub App once the review succeeds, never by the agent
    post_comment = models.BooleanField(default=False)
    page_url = models.URLField(max_length=500, blank=True, default="")  # linked from the comment
    comment_url = models.URLField(max_length=500, blank=True, default="")
    comment_error = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["pull", "head_sha"], name="review_once_per_head")
        ]
        indexes = [
            models.Index(fields=["requested_by", "created_at"], name="review_per_user_idx"),
            models.Index(fields=["project_key", "trigger", "created_at"], name="review_auto_idx"),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"agentic review {self.pk}: {self.repo}#{self.number} at {self.head_sha[:7]}"

    @property
    def path(self) -> str:
        return f"{self.pull.path}review/"

    @property
    def is_pending(self) -> bool:
        return self.status in PENDING

    @property
    def is_waiting(self) -> bool:
        return tasks.is_waiting(self)

    @property
    def short_sha(self) -> str:
        return self.head_sha[:7]

    def recent_steps(self, count: int = 6) -> list[str]:
        """The last things done, oldest first, as lines."""
        lines = [
            str(event.get("text", ""))
            for event in self.trace or ()
            if isinstance(event, dict)
            and event.get("kind") in ("prep", "tool", "text")
            and event.get("text")
        ]
        return lines[-count:]

    @property
    def findings(self) -> list[dict]:
        return [f for f in (self.record or {}).get("findings", []) if isinstance(f, dict)]

    def count(self, label: str) -> int:
        return sum(1 for f in self.findings if f.get("label") == label)

    @property
    def important(self) -> int:
        return self.count("important")

    @property
    def nits(self) -> int:
        return self.count("nit")

    @property
    def pre_existing(self) -> int:
        return self.count("pre-existing")

    @property
    def headline(self) -> str:
        """The findings as a sentence: "1 important finding and 1 nit"."""
        from .present import headline

        return headline(self.important, self.nits, self.pre_existing)

    @property
    def tier_steps(self) -> list[dict]:
        """The kit's three tiers, each marked reached or not, for a tier gauge."""
        from .present import tiers

        return tiers(str((self.record or {}).get("tier") or ""))
