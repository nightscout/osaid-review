"""What the fixture gateway knows about one pull request, and the arithmetic shared by the
hand-written and the made-up ones.

A `PullRecord` is everything the pull request page can ask GitHub about one pull request: its
commits, the files of every contiguous range of those commits, the conversation, the threads on
the code, and the checks of every commit. Both ways of making one (fixture_hand.py reads it from
fixtures/github_pulls.toml, fixture_synth.py invents it from the pull request's number) end in
`assemble`, which derives the totals, so the pieces always agree with one another: the files
add up to the counts in the detail, and the timeline carries the same checks as the commits.
"""

import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import datetime

from .gateway import (
    COMMENT,
    COMMITTED,
    Annotation,
    CheckRun,
    Commit,
    CommitChecks,
    FileChange,
    FileList,
    PullDetail,
    PullInfo,
    ReviewThread,
    StatusContext,
    Step,
    TimelineEvent,
)

FAILED_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "startup_failure", "cancelled", "action_required", "stale"}
)
PASSED_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


@dataclass(frozen=True)
class PullRecord:
    detail: PullDetail
    base_sha: str  # the parent of the first commit
    commits: tuple[Commit, ...]
    # Files changed by commits first..last (indices into `commits`), for every contiguous range
    ranges: dict[tuple[int, int], FileList]
    # Everything in the conversation except the commits, which come from `commits`
    events: tuple[TimelineEvent, ...]
    threads: tuple[ReviewThread, ...]
    checks: dict[str, CommitChecks]  # by full SHA; a commit with no entry has no checks
    annotations: dict[int, tuple[Annotation, ...]] = field(default_factory=dict)  # by check id
    steps: dict[int, tuple[Step, ...]] = field(default_factory=dict)  # by job id
    logs: dict[int, str] = field(default_factory=dict)  # by job id: the whole log, no timestamps

    @property
    def info(self) -> PullInfo:
        return self.detail.info

    def checks_at(self, sha: str) -> CommitChecks:
        return self.checks.get(sha) or CommitChecks(sha=sha, runs=(), statuses=())

    def timeline(self) -> tuple[TimelineEvent, ...]:
        """The conversation with a commit event for each commit, oldest first."""
        commit_events = [
            TimelineEvent(
                kind=COMMITTED,
                at=commit.committed_at,
                actor=commit.author_login,
                sha=commit.sha,
                message=commit.message,
                author_name=commit.author_name,
                checks=rollup(self.checks_at(commit.sha)),
            )
            for commit in self.commits
        ]
        return tuple(sorted([*commit_events, *self.events], key=lambda event: event.at))


# ---------------------------------------------------------------- checks arithmetic


def classify_run(run: CheckRun) -> str:
    """failed, running or passed."""
    if run.status != "completed":
        return "running"
    return "passed" if run.conclusion in PASSED_CONCLUSIONS else "failed"


def classify_status(status: StatusContext) -> str:
    return {"success": "passed", "pending": "running"}.get(status.state, "failed")


def tally(checks: CommitChecks) -> tuple[int, int, int]:
    """(failed, running, passed) over the runs and the commit statuses."""
    kinds = [classify_run(run) for run in checks.runs]
    kinds += [classify_status(status) for status in checks.statuses]
    return kinds.count("failed"), kinds.count("running"), kinds.count("passed")


def rollup(checks: CommitChecks) -> str:
    """GitHub's rollup: failure beats pending beats success; "" when there is nothing."""
    failed, running, passed = tally(checks)
    if failed:
        return "failure"
    if running:
        return "pending"
    return "success" if passed else ""


# ---------------------------------------------------------------- small builders


def stable_number(*parts: object, modulus: int = 10**9) -> int:
    """A number that depends only on its parts, the same in every process."""
    digest = hashlib.sha256("/".join(str(part) for part in parts).encode()).hexdigest()
    return int(digest[:12], 16) % modulus


def stable_sha(repo: str, number: int, label: str) -> str:
    return hashlib.sha256(f"{repo}#{number}/{label}".encode()).hexdigest()[:40]


def body_to_html(text: str) -> str:
    """GitHub's rendering of a plain description, in the cases the invented ones use:
    paragraphs, line breaks and `code`. Everything is escaped."""
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text.strip()) if part.strip()]
    out = []
    for paragraph in paragraphs:
        escaped = html.escape(paragraph, quote=False)
        escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
        out.append(f'<p dir="auto">{escaped.replace(chr(10), "<br>" + chr(10))}</p>')
    return "\n".join(out)


def patch_counts(patch: str | None) -> tuple[int, int]:
    """(additions, deletions) of a patch made of hunks."""
    if not patch:
        return 0, 0
    lines = [line for line in patch.split("\n") if not line.startswith("@@")]
    return (
        sum(line.startswith("+") for line in lines),
        sum(line.startswith("-") for line in lines),
    )


def file_change(path: str, status: str, patch: str | None, previous_path: str = "") -> FileChange:
    additions, deletions = patch_counts(patch)
    return FileChange(path, previous_path, status, additions, deletions, patch)


def file_list(files: list[FileChange]) -> FileList:
    return FileList(tuple(sorted(files, key=lambda change: change.path)))


def author_name(login: str) -> str:
    """An invented display name for an invented login: "example-dev" is "Example Dev"."""
    return " ".join(word.capitalize() for word in login.split("-"))


# ---------------------------------------------------------------- putting it together


def assemble(
    info: PullInfo,
    *,
    body_html: str,
    created_at: datetime,
    base_sha: str,
    commits: list[Commit],
    ranges: dict[tuple[int, int], FileList],
    events: list[TimelineEvent],
    threads: list[ReviewThread],
    checks: dict[str, CommitChecks],
    annotations: dict[int, tuple[Annotation, ...]],
    steps: dict[int, tuple[Step, ...]],
    logs: dict[int, str],
    merged_at: datetime | None = None,
    closed_at: datetime | None = None,
) -> PullRecord:
    whole = ranges[(0, len(commits) - 1)].files
    comments = sum(event.kind == COMMENT for event in events)
    comments += sum(len(thread.comments) for thread in threads)
    detail = PullDetail(
        info=info,
        body_html=body_html,
        created_at=created_at,
        additions=sum(change.additions for change in whole),
        deletions=sum(change.deletions for change in whole),
        changed_files=len(whole),
        commits=len(commits),
        comments=comments,
        merged_at=merged_at,
        closed_at=closed_at,
    )
    return PullRecord(
        detail=detail,
        base_sha=base_sha,
        commits=tuple(commits),
        ranges=ranges,
        events=tuple(events),
        threads=tuple(threads),
        checks=checks,
        annotations=annotations,
        steps=steps,
        logs=logs,
    )
