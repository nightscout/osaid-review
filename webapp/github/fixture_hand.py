"""Reads a hand-written pull request history from fixtures/github_pulls.toml.

One pull request there (the settings-screen change in a private repository) is written out in
full: three commits, the diff of every range of them, a conversation with every kind of body,
threads on the code and the checks of each commit. This module turns those tables into a
`PullRecord`. Times are written as "hours ago" and resolved against the gateway's clock, so the
demo keeps looking recent.

Two conveniences for the file's author, because editors strip trailing spaces: a line of a
patch that is empty means a blank line of context (git writes a single space), and a patch has
no final newline (GitHub's has none either).
"""

from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from .fixture_records import PullRecord, assemble, author_name, file_change, file_list
from .gateway import (
    COMMITTED,
    TIMELINE_KINDS,
    Annotation,
    CheckRun,
    Commit,
    CommitChecks,
    FileList,
    PullInfo,
    ReviewThread,
    StatusContext,
    Step,
    ThreadComment,
    TimelineEvent,
)


def _ago(now: datetime, hours: float) -> datetime:
    return now - timedelta(hours=float(hours))


def _patch(text: str) -> str:
    return "\n".join(" " if line == "" else line for line in text.rstrip("\n").split("\n"))


class _Pull:
    """One pull request's tables, with the lookups they share."""

    def __init__(self, info: PullInfo, rows: dict[str, Any], now: datetime) -> None:
        self.info, self.rows, self.now = info, rows, now
        self.what = f"{info.repo}#{info.number}"
        self.commits = self._commits()

    def commit_index(self, prefix: str) -> int:
        found = [i for i, c in enumerate(self.commits) if c.sha.startswith(prefix)]
        if len(found) != 1:
            raise ImproperlyConfigured(f"{self.what}: {prefix!r} is not one of its commits.")
        return found[0]

    def _commits(self) -> list[Commit]:
        commits, parent = [], self.rows["pull"]["base_sha"]
        for row in self.rows["commits"]:
            commits.append(
                Commit(
                    sha=row["sha"],
                    message=row["message"],
                    author_login=row["author"],
                    author_name=row.get("author_name", author_name(row["author"])),
                    authored_at=_ago(self.now, row["authored_hours_ago"]),
                    committed_at=_ago(self.now, row["committed_hours_ago"]),
                    parents=(parent,),
                )
            )
            parent = row["sha"]
        return commits

    def ranges(self) -> dict[tuple[int, int], FileList]:
        ranges = {}
        for row in self.rows["ranges"]:
            key = (self.commit_index(row["first"]), self.commit_index(row["last"]))
            ranges[key] = file_list(
                [
                    file_change(
                        f["path"], f["status"], _patch(f["patch"]), f.get("previous_path", "")
                    )
                    for f in row["files"]
                ]
            )
        n = len(self.commits)
        missing = [(a, b) for a in range(n) for b in range(a, n) if (a, b) not in ranges]
        if missing:
            raise ImproperlyConfigured(f"{self.what}: no files for the ranges {missing}.")
        return ranges

    def events(self) -> list[TimelineEvent]:
        events = []
        for row in self.rows["events"]:
            if row["kind"] not in TIMELINE_KINDS or row["kind"] == COMMITTED:
                raise ImproperlyConfigured(f"{self.what}: event kind {row['kind']!r}.")
            events.append(
                TimelineEvent(
                    kind=row["kind"],
                    at=_ago(self.now, row["hours_ago"]),
                    actor=row.get("actor", ""),
                    actor_is_bot=bool(row.get("actor_is_bot", False)),
                    body_html=row.get("body_html", ""),
                    html_url=row.get("html_url", ""),
                    review_state=row.get("review_state", ""),
                    review_comments=int(row.get("review_comments", 0)),
                )
            )
        return events

    def threads(self) -> list[ReviewThread]:
        threads = []
        for row in self.rows["threads"]:
            comments = tuple(
                ThreadComment(
                    author=c["author"],
                    body_html=c["body_html"],
                    created_at=_ago(self.now, c["hours_ago"]),
                    html_url=c["html_url"],
                    review_id=c.get("review_id"),
                )
                for c in row["comments"]
            )
            threads.append(
                ReviewThread(
                    path=row["path"],
                    line=row.get("line"),
                    original_line=row.get("original_line"),
                    side=row.get("side", "RIGHT"),
                    resolved=bool(row.get("resolved", False)),
                    outdated=bool(row.get("outdated", False)),
                    commit_sha=self.commits[self.commit_index(row["commit"])].sha,
                    comments=comments,
                )
            )
        return threads

    def checks(self) -> tuple[dict, dict, dict, dict]:
        checks, annotations, steps, logs = {}, {}, {}, {}
        for row in self.rows["checks"]:
            sha = self.commits[self.commit_index(row["commit"])].sha
            runs = []
            for run_row in row.get("runs", []):
                run = self._run(run_row)
                runs.append(run)
                annotations[run.id] = self._annotations(run_row)
                steps[run.id] = self._steps(run_row, run)
                if "log" in run_row:
                    logs[run.id] = run_row["log"].rstrip("\n")
            statuses = tuple(
                StatusContext(
                    context=s["context"],
                    state=s["state"],
                    description=s.get("description", ""),
                    target_url=s.get("target_url", ""),
                    updated_at=_ago(self.now, s["updated_hours_ago"]),
                )
                for s in row.get("statuses", [])
            )
            checks[sha] = CommitChecks(
                sha=sha,
                runs=tuple(runs),
                statuses=statuses,
                awaiting_approval=int(row.get("awaiting_approval", 0)),
                approval_url=row.get("approval_url", ""),
            )
        return checks, annotations, steps, logs

    def _run(self, row: dict[str, Any]) -> CheckRun:
        status = row.get("status", "completed")
        started = _ago(self.now, row["started_hours_ago"]) if "started_hours_ago" in row else None
        done = None
        if status == "completed" and started is not None:
            done = started + timedelta(seconds=row["seconds"])
        job = row["id"]
        return CheckRun(
            id=job,
            name=row["name"],
            workflow=row.get("workflow", ""),
            status=status,
            conclusion=row.get("conclusion", ""),
            started_at=started,
            completed_at=done,
            html_url=f"https://github.com/{self.info.repo}/actions/runs/{row['run']}/job/{job}",
            is_actions=True,
            annotation_count=len(row.get("annotations", [])),
            title=row.get("title", ""),
        )

    @staticmethod
    def _annotations(row: dict[str, Any]) -> tuple[Annotation, ...]:
        return tuple(
            Annotation(
                path=a["path"],
                start_line=a["line"],
                end_line=a.get("end_line", a["line"]),
                level=a.get("level", "failure"),
                message=a["message"],
                title=a.get("title", ""),
            )
            for a in row.get("annotations", [])
        )

    @staticmethod
    def _steps(row: dict[str, Any], run: CheckRun) -> tuple[Step, ...]:
        steps, clock = [], run.started_at
        for number, s in enumerate(row.get("steps", []), 1):
            conclusion = s.get("conclusion", "")
            status = "completed" if conclusion else s.get("status", "queued")
            begun = clock if status != "queued" else None
            done = None
            if status == "completed" and clock is not None:
                done = clock + timedelta(seconds=s.get("seconds", 0))
                clock = done
            steps.append(Step(number, s["name"], status, conclusion, begun, done))
        return tuple(steps)


def build_hand_record(info: PullInfo, rows: dict[str, Any], now: datetime) -> PullRecord:
    """`rows` holds this pull request's tables: "pull" (a dict) and the lists "commits",
    "ranges", "events", "threads" and "checks"."""
    pull = _Pull(info, rows, now)
    checks, annotations, steps, logs = pull.checks()
    events = pull.events()
    head = rows["pull"]
    return assemble(
        info,
        body_html=head["body_html"].strip(),
        created_at=_ago(now, head["created_hours_ago"]),
        base_sha=head["base_sha"],
        commits=pull.commits,
        ranges=pull.ranges(),
        events=events,
        threads=pull.threads(),
        checks=checks,
        annotations=annotations,
        steps=steps,
        logs=logs,
    )
