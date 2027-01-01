"""What is saved about test runs: the run itself, and the audit trail of who asked for what.

A run keeps everything its page needs in its own row, so it still displays after its strategy
is renamed or removed: a snapshot of the strategy, copies of the pull request's facts, exactly
the inputs that were sent. Runs are never deleted from the UI. Plain ORM and JSONField only.
"""

from django.conf import settings
from django.db import models

from publicruns.fields import PublicRun

STARTING = "starting"
START_FAILED = "start_failed"
QUEUED = "queued"
IN_PROGRESS = "in_progress"
COMPLETED = "completed"
STATES = (STARTING, START_FAILED, QUEUED, IN_PROGRESS, COMPLETED)
ACTIVE_STATES = (STARTING, QUEUED, IN_PROGRESS)

# Said of a run whose request to start never finished (stale.py): it may have gone through
START_UNFINISHED = (
    "The request to start did not finish. Check the strategy's own page before starting it again."
)

RESULTS_STATES = ("pending", "stored", "missing", "too_large", "failed")

# The words the interface uses for the run state and the verdict, and the chip colour of each
VERDICT_LABELS = {
    "works": ("Works as expected", "ok"),
    "partial": ("Partly verified", "warn"),
    "broken": ("Not working as expected", "bad"),
    "inconclusive": ("Inconclusive", "warn"),
    "": ("No verdict", "none"),
}


class TestRun(PublicRun):
    public_prefix = "/public/runs/"

    __test__ = False  # not a pytest class

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="test_runs"
    )
    requested_login = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    project_key = models.CharField(max_length=64)
    strategy_key = models.CharField(max_length=64)
    # The way it was run: the key of one of the strategy's runners ("actions", "local", ...)
    runner_key = models.CharField(max_length=64, blank=True, default="")
    # The strategy and its runner as they were when the run began: project name, label, summary,
    # runner_key, runner_label, runs_on, typical_minutes, driver, result (the adapter's key),
    # capabilities, provides, driver_config, connection, max_per_user, limit_hours. An older
    # run's may instead carry max_per_user_per_day, or max_active, which is no longer a setting;
    # nothing reads these back.
    # Drivers read only this, never the registry.
    strategy_snapshot = models.JSONField(default=dict)

    pull = models.ForeignKey("pulls.PullRequest", on_delete=models.PROTECT, related_name="runs")
    repo = models.CharField(max_length=200)
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=1000)
    head_sha_at_request = models.CharField(max_length=64)
    head_repo = models.CharField(max_length=200, blank=True, default="")
    is_fork = models.BooleanField(default=False)
    author_login = models.CharField(max_length=200)
    author_association = models.CharField(max_length=40, blank=True, default="")
    role = models.CharField(max_length=8)  # root | other: the repository's role in the project

    inputs = models.JSONField(default=dict)  # exactly what was sent
    options = models.JSONField(default=list)  # [{label, value_label}], in field order
    field_values = models.JSONField(default=dict)  # the form's values, to test again with them
    instructions = models.TextField(blank=True, default="")

    external_id = models.CharField(max_length=200, blank=True, default="")
    external_url = models.CharField(max_length=500, blank=True, default="")
    driver_state = models.JSONField(default=dict)

    state = models.CharField(max_length=16, default=STARTING)
    conclusion = models.CharField(max_length=16, blank=True, default="")
    failure_reason = models.TextField(blank=True, default="")
    steps = models.JSONField(default=list)
    synced_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    verdict = models.CharField(max_length=16, blank=True, default="")
    # With "partial": the biggest thing the test could not check
    gap = models.CharField(max_length=120, blank=True, default="", db_default="")
    summary = models.TextField(blank=True, default="")
    comment = models.TextField(blank=True, default="")
    # The comment posted on the pull request by the bot App (runs/comment.py, or by itself when the
    # run ended: publicruns/autocomment.py): its address, whom it is for and when, or why it could
    # not be posted. Posted once.
    comment_url = models.CharField(max_length=500, blank=True, default="")
    comment_error = models.TextField(blank=True, default="")
    comment_login = models.CharField(max_length=200, blank=True, default="")
    comment_at = models.DateTimeField(null=True, blank=True)
    tested = models.JSONField(default=list)
    results_state = models.CharField(max_length=16, default="pending")
    report_key = models.CharField(max_length=300, blank=True, default="")

    # The local mode it was started under ("" when deployed), and the driver that executed it
    local_mode = models.CharField(max_length=16, blank=True, default="")
    driver_used = models.CharField(max_length=64, blank=True, default="")

    cancelled_by_login = models.CharField(max_length=200, blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # The API token it was started with (never its secret); empty when started from a session
    via_token = models.ForeignKey(
        "tokens.ApiToken", null=True, blank=True, on_delete=models.SET_NULL, related_name="runs"
    )

    class Meta:
        indexes = [
            models.Index(fields=["project_key", "strategy_key", "state"], name="run_active_idx"),
            models.Index(
                fields=["requested_by", "project_key", "strategy_key", "created_at"],
                name="run_per_user_idx",
            ),
            models.Index(fields=["pull", "project_key", "-created_at"], name="run_latest_idx"),
            models.Index(fields=["-created_at"], name="run_recent_idx"),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"run {self.pk}: {self.repo}#{self.number}"

    @property
    def path(self) -> str:
        return f"/runs/{self.pk}/"

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def short_sha(self) -> str:
        return self.head_sha_at_request[:7]

    @property
    def repo_name(self) -> str:
        """The repository without its owner: "TandemKit"."""
        return self.repo.rpartition("/")[2]

    @property
    def snapshot(self) -> dict:
        return self.strategy_snapshot or {}

    @property
    def label(self) -> str:
        return self.snapshot.get("label", self.strategy_key)

    @property
    def project_name(self) -> str:
        return self.snapshot.get("project_name", self.project_key)

    @property
    def runner_label(self) -> str:
        """How it was run, "GitHub Actions" ("" for a run from before runners had names)."""
        return str(self.snapshot.get("runner_label", ""))

    @property
    def title_line(self) -> str:
        """ "Simulator test" with the project in front of it: "Project · Simulator test"."""
        return f"{self.project_name} · {self.label}"

    @property
    def full_name(self) -> str:
        """The same as words in a sentence: "Project Simulator test"."""
        return f"{self.project_name} {self.label}"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(self.snapshot.get("capabilities", ()))

    @property
    def provides(self) -> frozenset[str]:
        return frozenset(self.snapshot.get("provides", ()))

    @property
    def stand_in(self) -> bool:
        """Whether something other than the strategy's own driver executed it (local mode)."""
        return bool(self.driver_used) and self.driver_used != self.snapshot.get("driver")

    @property
    def safe_external_url(self) -> str:
        """The strategy's own log page, only when it is an https link."""
        return self.external_url if self.external_url.startswith("https://") else ""

    @property
    def safe_comment_url(self) -> str:
        """The posted comment's address, only when it is a GitHub https link."""
        return self.comment_url if self.comment_url.startswith("https://github.com/") else ""

    @property
    def state_display(self) -> tuple[str, str]:
        """(label, chip class) for the run state, in the interface's words."""
        if self.state == START_FAILED:
            return "Could not start", "bad"
        if self.state == STARTING:
            return "Starting", ""
        if self.state == QUEUED:
            return "Queued", ""
        if self.state == IN_PROGRESS:
            return "Running", "run"
        if self.conclusion == "cancelled":
            return "Cancelled", ""
        if self.conclusion in ("failure", "timed_out"):
            return "Failed", "bad"
        return "Finished", "ok"

    @property
    def state_label(self) -> str:
        return self.state_display[0]

    @property
    def verdict_display(self) -> tuple[str, str]:
        return VERDICT_LABELS.get(self.verdict, VERDICT_LABELS[""])

    @property
    def verdict_line(self) -> str:
        """The verdict, and what it leaves open."""
        label = self.verdict_display[0]
        return f"{label}: {self.gap}" if self.gap else label

    @property
    def shows_verdict(self) -> bool:
        """The list's Result cell shows the verdict once the run finished and has one."""
        return self.state == COMPLETED and self.conclusion == "success" and bool(self.verdict)

    @property
    def result_display(self) -> tuple[str, str]:
        """What a list shows in its Result cell: the verdict when there is one, else the state."""
        return self.verdict_display if self.shows_verdict else self.state_display

    @property
    def failure_text(self) -> str:
        reason = self.failure_reason.strip()
        if reason == START_UNFINISHED:  # the request may have gone through: do not say it did not
            return reason
        return reason if reason.endswith("Nothing ran.") else f"{reason} Nothing ran.".strip()

    @property
    def match_overdue(self) -> bool:
        """The driver has looked for this run for a long time without GitHub showing it. The run
        stays queued; the page says so, and nothing is failed or started again."""
        return bool(self.driver_state.get("match_overdue")) and self.state in (STARTING, QUEUED)

    @property
    def took_seconds(self) -> int | None:
        if self.started_at is None or self.completed_at is None:
            return None
        return max(0, int((self.completed_at - self.started_at).total_seconds()))

    @property
    def failed_step(self) -> str:
        """The name of the step a failed run broke at, when its driver reported steps."""
        for step in self.steps or ():
            if step.get("conclusion") == "failure":
                return str(step.get("name", ""))
        return ""

    @property
    def newer_commits(self) -> bool:
        """The pull request's head has moved on since this run was asked for."""
        return bool(self.pull_id) and self.pull.head_sha != self.head_sha_at_request


class AuditEvent(models.Model):
    """Every start, refused start, cancel and refused cancel, every autofill asked for, every
    agentic review asked for, refused or posted, every run comment posted or refused, every
    change of a pull request's assignees made or refused, and every API token made or revoked:
    who, when, where, and exactly what. `via_token` is the API token the request came
    with (never its secret), empty for a browser session's."""

    START = "start"
    START_REFUSED = "start_refused"
    CANCEL = "cancel"
    CANCEL_REFUSED = "cancel_refused"
    AUTOFILL = "autofill"
    TOKEN_CREATED = "token_created"  # noqa: S105  (an action's name, not a secret)
    TOKEN_REVOKED = "token_revoked"  # noqa: S105
    MCP_CONNECTED = "mcp_connected"
    MCP_REVOKED = "mcp_revoked"
    # agentic reviews (reviews/): asked for, refused, and posted on the pull request
    REVIEW = "review"
    REVIEW_REFUSED = "review_refused"
    REVIEW_COMMENT = "review_comment"
    # a finished run's comment posted on its pull request by the bot, or refused (runs/comment.py)
    RUN_COMMENT = "run_comment"
    RUN_COMMENT_REFUSED = "comment_refused"
    # who a pull request is assigned to, changed on GitHub by the bot, or refused (pulls/assign.py)
    ASSIGN = "assign"
    ASSIGN_REFUSED = "assign_refused"

    action = models.CharField(max_length=16)
    login = models.CharField(max_length=200)
    at = models.DateTimeField(auto_now_add=True)
    project_key = models.CharField(max_length=64, blank=True, default="")
    strategy_key = models.CharField(max_length=64, blank=True, default="")
    run = models.ForeignKey(
        TestRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_events"
    )
    # The pull request it is about, when it has a saved row. `repo` and `number` name it as
    # well, so a refusal about a pull request with no saved row still says which one.
    pull = models.ForeignKey(
        "pulls.PullRequest",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    repo = models.CharField(max_length=200, blank=True, default="")
    number = models.PositiveIntegerField(null=True, blank=True)
    inputs = models.JSONField(default=dict)
    detail = models.TextField(blank=True, default="")
    via_token = models.ForeignKey(
        "tokens.ApiToken",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )

    class Meta:
        indexes = [models.Index(fields=["-at"], name="audit_recent_idx")]
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} by {self.login} at {self.at:%Y-%m-%d %H:%M}"
