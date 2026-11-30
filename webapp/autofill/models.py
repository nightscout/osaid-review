"""What is saved about an autofill: one agent session that filled in a strategy's form for one
person, from one commit of a pull request.

The row holds everything its page shows, before and after: what it fills (the pull request, the
project and strategy, the commit), who asked and when, how it ran (the backend, the model, the
process), what it answered (`values` and `reasons`, after the form checked them), what it cost
(`usage`) and what it did along the way (`trace`). The session's files (the context it read, the
code, the raw stream, the log) are in its work folder, autofill.runner.work_dir.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
STATUSES = (QUEUED, RUNNING, SUCCEEDED, FAILED)
PENDING = (QUEUED, RUNNING)


class Autofill(models.Model):
    # what it fills
    pull = models.ForeignKey(
        "pulls.PullRequest", on_delete=models.PROTECT, related_name="autofills"
    )
    project_key = models.CharField(max_length=64)
    strategy_key = models.CharField(max_length=64)
    repo = models.CharField(max_length=200)
    number = models.PositiveIntegerField()
    head_sha = models.CharField(max_length=64)  # the commit whose code it read
    role = models.CharField(max_length=8)  # root | other: the repository's role in the project
    # The repository the form is drawn for: the pull request's own, or for a fork, the original
    form_repo = models.CharField(max_length=200)

    # who and when
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="autofills"
    )
    requested_login = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    # how it ran
    status = models.CharField(max_length=10, default=QUEUED)
    backend = models.CharField(max_length=8)  # claude | fake
    model = models.CharField(max_length=100, blank=True, default="")
    # The process that runs it, and the computer it runs on: a page that finds the process gone
    # there while the row still says it is running fails it
    pid = models.PositiveIntegerField(null=True, blank=True)
    host = models.CharField(max_length=255, blank=True, default="")

    # its output
    values = models.JSONField(default=dict)  # input -> value the form accepted (typed)
    reasons = models.JSONField(default=dict)  # input -> one sentence, or why it was dropped
    error = models.CharField(max_length=500, blank=True, default="")  # our own words, never theirs
    # turns, tokens and cost, from the session's result
    usage = models.JSONField(default=dict)
    # What the session did, as it streamed in: [{"at": seconds, "kind", "text", ...}]
    trace = models.JSONField(default=list)

    class Meta:
        indexes = [
            models.Index(fields=["requested_by", "created_at"], name="autofill_per_user_idx"),
            models.Index(
                fields=["pull", "project_key", "strategy_key", "status"], name="autofill_pull_idx"
            ),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"autofill {self.pk}: {self.repo}#{self.number}"

    @property
    def path(self) -> str:
        return f"{self.pull.path}testing/autofill/{self.pk}/"

    @property
    def is_pending(self) -> bool:
        return self.status in PENDING

    @property
    def short_sha(self) -> str:
        return self.head_sha[:7]

    @property
    def model_label(self) -> str:
        """Who filled it, as the page says: the model, or the offline stand-in."""
        return self.model if self.backend == "claude" else "the offline stand-in"

    @property
    def elapsed_seconds(self) -> int:
        """How long it has run (or ran), from when it was asked for."""
        end = self.finished_at or timezone.now()
        return max(0, int((end - self.created_at).total_seconds()))

    @property
    def elapsed(self) -> str:
        """ "1 min 05 s" """
        seconds = self.elapsed_seconds
        if seconds < 60:
            return f"{seconds} s"
        return f"{seconds // 60} min {seconds % 60:02d} s"

    def recent_steps(self, count: int = 6) -> list[str]:
        """The last things the agent did, oldest first, as lines: "Read context/pr.diff"."""
        lines = [
            str(event.get("text", ""))
            for event in self.trace or ()
            if isinstance(event, dict)
            and event.get("kind") in ("tool", "text")
            and event.get("text")
        ]
        return lines[-count:]
