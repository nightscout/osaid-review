"""A commit's checks as the pages show them: each one's outcome in a word, and the counts.

GitHub has two kinds (check runs, and the older commit statuses) with their own words for how
each went. The pages use one set of four, and the glyph-and-word style for CI throughout:
failed, running, passed, and skipped (neutral and skipped ones, which are not failures but did
not pass either). Skipped ones are counted on their own, as GitHub's summary does ("2 failing,
2 skipped, 10 successful").
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from github.gateway import CheckRun, CommitChecks, StatusContext, Step

from . import clock

FAILED = "failure"
RUNNING = "running"
PASSED = "success"
SKIPPED = "skipped"

_FAILED_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "cancelled", "startup_failure", "action_required", "stale"}
)
_SKIPPED_CONCLUSIONS = frozenset({"neutral", "skipped"})

WORDS = {FAILED: "Failed", RUNNING: "Running", PASSED: "Passed", SKIPPED: "Skipped"}
# What the ci-* classes of the stylesheet are called
GLYPH = {FAILED: "failure", RUNNING: "running", PASSED: "success", SKIPPED: "skipped"}


def run_outcome(run: CheckRun) -> str:
    if run.status != "completed":
        return RUNNING
    if run.conclusion in _FAILED_CONCLUSIONS:
        return FAILED
    if run.conclusion in _SKIPPED_CONCLUSIONS:
        return SKIPPED
    return PASSED


def status_outcome(status: StatusContext) -> str:
    if status.state == "pending":
        return RUNNING
    if status.state in ("failure", "error"):
        return FAILED
    return PASSED


def is_failed_step(step: Step) -> bool:
    return step.conclusion in _FAILED_CONCLUSIONS


def failed_step(steps: Sequence[Step] | None) -> Step | None:
    """The first step of a job that failed, if any."""
    return next((step for step in steps or () if is_failed_step(step)), None)


def safe_link(url: str) -> str:
    """`url` when it is a plain web address, else "". A commit status's link is whatever the
    service that set it said, so it is never put in a page unchecked."""
    url = (url or "").strip()
    return url if url.lower().startswith(("https://", "http://")) else ""


def took(start: datetime | None, end: datetime | None) -> str:
    """How long something took or has taken so far: "48s", "1m 12s", "1h 08m"; "" unknown."""
    if start is None:
        return ""
    seconds = max(0, int(((end or clock.now()) - start).total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


@dataclass(frozen=True)
class CheckItem:
    """One check run or commit status, ready for a template."""

    key: str  # "run-<id>" or "status-<context>": what ?check= on the Checks tab names
    name: str
    workflow: str  # "" for a status
    outcome: str  # FAILED | RUNNING | PASSED | SKIPPED
    took: str
    github_url: str  # a check's page on github.com; a status's own link (any host), or ""
    run: CheckRun | None = None
    status: StatusContext | None = None

    @property
    def glyph(self) -> str:
        return GLYPH[self.outcome]

    @property
    def word(self) -> str:
        return WORDS[self.outcome]

    @property
    def full_name(self) -> str:
        """ "workflow / job" as GitHub writes it, or just the name."""
        return f"{self.workflow} / {self.name}" if self.workflow else self.name


@dataclass(frozen=True)
class Summary:
    sha: str
    items: tuple[CheckItem, ...]  # failed first, then running, then passed and skipped
    awaiting_approval: int
    approval_url: str

    def _count(self, *outcomes: str) -> int:
        return sum(1 for item in self.items if item.outcome in outcomes)

    @property
    def failed(self) -> int:
        return self._count(FAILED)

    @property
    def running(self) -> int:
        return self._count(RUNNING)

    @property
    def passed(self) -> int:
        return self._count(PASSED)

    @property
    def skipped(self) -> int:
        return self._count(SKIPPED)

    @property
    def state(self) -> str:
        """The one glyph for the whole commit: failure, running, success; "" with no checks."""
        if self.failed:
            return GLYPH[FAILED]
        if self.running:
            return GLYPH[RUNNING]
        return GLYPH[PASSED] if self.items else ""

    @property
    def label(self) -> str:
        """The words beside that glyph: "2 failed", "1 running", "Checks passed"."""
        if self.failed:
            return f"{self.failed} failed"
        if self.running:
            return f"{self.running} running"
        return "Checks passed" if self.items else ""

    def find(self, key: str) -> CheckItem | None:
        return next((item for item in self.items if item.key == key), None)


_ORDER = {FAILED: 0, RUNNING: 1, PASSED: 2, SKIPPED: 3}


def summarise(checks: CommitChecks) -> Summary:
    items = [
        CheckItem(
            key=f"run-{run.id}",
            name=run.name,
            workflow=run.workflow,
            outcome=run_outcome(run),
            took=took(run.started_at, run.completed_at),
            github_url=safe_link(run.html_url),
            run=run,
        )
        for run in checks.runs
    ] + [
        CheckItem(
            key=f"status-{status.context}",
            name=status.context,
            workflow="",
            outcome=status_outcome(status),
            took="",
            github_url=safe_link(status.target_url),
            status=status,
        )
        for status in checks.statuses
    ]
    items.sort(key=lambda item: (_ORDER[item.outcome], item.workflow.lower(), item.name.lower()))
    return Summary(checks.sha, tuple(items), checks.awaiting_approval, checks.approval_url)
