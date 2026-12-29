"""The pull request page's reads (`PullReads`), answered from invented data with no network.

`FixturePullReads` is mixed into `FixtureGateway`, which supplies `pulls`, `_down()` and
`_visible()`. A pull request's history comes from one of two places: a hand-written one in
fixtures/github_pulls.toml (fixture_hand.py), or one invented from its name (fixture_synth.py).
Either way it is built on first use and kept, so a gateway answers the same thing every time.
The reads fail like the real ones do: an outage raises GitHubUnavailable, and anything that is
not there, or is in a repository the app cannot read, raises NotFound.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from . import people
from .fixture_demo import shaped
from .fixture_hand import build_hand_record
from .fixture_media import FixtureMedia
from .fixture_records import PullRecord, rollup, tally
from .fixture_synth import synthesize_record
from .gateway import (
    REVIEW,
    Annotation,
    Commit,
    CommitChecks,
    CommitDiff,
    FileList,
    JobLog,
    Media,
    NotFound,
    Participant,
    PullDetail,
    PullInfo,
    ReviewThread,
    RowFacts,
    RowFactsPage,
    Step,
    Timeline,
)

MIN_SHA_PREFIX = 7
_NO_STEP_TIME = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)  # for a log with no step to date it by


def _key(repo: str, number: int) -> str:
    return f"{repo}#{number}".lower()


def _index_by_pull(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["pull"].lower(), []).append(row)
    return out


def _log_step(steps: Sequence[Step]) -> Step | None:
    """The step an invented log's lines were written in: the one that failed, else the one still
    running, else the last that ran."""
    return (
        next((s for s in steps if s.conclusion == "failure"), None)
        or next((s for s in steps if s.status == "in_progress"), None)
        or next((s for s in reversed(steps) if s.started_at and s.conclusion != "skipped"), None)
    )


def stamped_log(text: str, steps: Sequence[Step]) -> JobLog:
    """An invented log as GitHub serves one: each line starting with a timestamp. The invented
    logs are the end of a job's log, written by one step, so their lines are spread over that
    step's time, a tenth of a second apart when it has not ended."""
    lines = text.split("\n")
    step = _log_step(steps)
    begun = step.started_at if step and step.started_at else _NO_STEP_TIME
    if step and step.completed_at:
        gap = (step.completed_at - begun) / len(lines)
    else:
        gap = timedelta(milliseconds=100)
    return JobLog(
        tuple(f"{_stamp(begun + gap * n)} {line}" for n, line in enumerate(lines)), cut=True
    )


def _stamp(at: datetime) -> str:
    """GitHub's form: 2026-11-27T21:43:24.2874614Z (seven digits of a second)."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def review_decision(record: PullRecord) -> str:
    """GitHub's review decision from each reviewer's latest approval or request for changes."""
    latest: dict[str, str] = {}
    for event in sorted(record.events, key=lambda e: e.at):
        if event.kind != REVIEW:
            continue
        if event.review_state in ("approved", "changes_requested"):
            latest[event.actor] = event.review_state
        elif event.review_state == "dismissed":
            latest.pop(event.actor, None)
    if "changes_requested" in latest.values():
        return "changes_requested"
    if "approved" in latest.values():
        return "approved"
    return "" if record.info.draft else "review_required"


def participants(record: PullRecord) -> tuple[Participant, ...]:
    """Who other than the author reviewed or commented, as GitHub's row facts give them
    (RowFacts.people)."""
    return people.participants(record.events, record.info.author_login)


def awaiting_approval(record: PullRecord, workflows: int, url: str) -> PullRecord:
    """The same pull request with its workflows held for a maintainer's approval: no checks run
    at any commit, and the head says how many are waiting."""
    head = record.commits[-1].sha
    waiting = CommitChecks(head, (), (), awaiting_approval=workflows, approval_url=url)
    return replace(record, checks={head: waiting}, annotations={}, steps={}, logs={})


class FixturePullReads:
    pulls: list[PullInfo]

    def _setup_pull_reads(
        self, pull_data: dict[str, Any] | None, media_dir: Path | None, now: datetime
    ) -> None:
        data = pull_data or {}
        self._now = now
        self._shapes: dict[str, dict[str, Any]] = {}
        self._records: dict[PullInfo, PullRecord] = {}
        self._hand: dict[str, dict[str, Any]] = {}
        tables = {
            name: _index_by_pull(data.get(name, []))
            for name in ("commits", "ranges", "events", "threads", "checks")
        }
        for row in data.get("pulls", []):
            key = row["pull"].lower()
            self._hand[key] = {
                "pull": row,
                **{name: by_pull.get(key, []) for name, by_pull in tables.items()},
            }
        self._approvals = {row["pull"].lower(): row for row in data.get("pending_approval", [])}
        entries = data.get("media", [])
        self._media = FixtureMedia(media_dir, entries) if entries and media_dir else None

    # ---- building and finding records

    def _build(self, info: PullInfo) -> PullRecord:
        key = _key(info.repo, info.number)
        if key in self._hand:
            record = build_hand_record(info, self._hand[key], self._now)
        else:
            record = synthesize_record(info, self._now)
        if key in self._shapes:
            record = shaped(record, self._shapes[key], self._now)
        if key in self._approvals:
            row = self._approvals[key]
            record = awaiting_approval(record, int(row["workflows"]), row["url"])
        return record

    def _record(self, full_name: str, number: int) -> PullRecord:
        repo = self._visible(full_name).info.full_name
        for info in self.pulls:
            if info.repo == repo and info.number == number:
                cached = self._records.get(info)
                if cached is None:
                    cached = self._records[info] = self._build(info)
                return cached
        raise NotFound(f"{full_name}#{number}")

    def _records_of(self, full_name: str) -> list[PullRecord]:
        repo = self._visible(full_name).info.full_name
        return [self._record(repo, info.number) for info in self.pulls if info.repo == repo]

    def _locate(self, full_name: str, sha: str) -> tuple[PullRecord, int]:
        """The pull request that has the commit, and its place in that pull request. A SHA may
        be abbreviated to seven characters or more, as on github.com."""
        wanted = sha.strip().lower()
        if len(wanted) < MIN_SHA_PREFIX:
            raise NotFound(sha)
        found = [
            (record, index)
            for record in self._records_of(full_name)
            for index, commit in enumerate(record.commits)
            if commit.sha.startswith(wanted)
        ]
        if len({record.commits[index].sha for record, index in found}) != 1:
            raise NotFound(sha)
        return found[0]

    # ---- the pull request itself

    def get_pull_detail(self, full_name: str, number: int) -> PullDetail:
        self._down()
        return self._record(full_name, number).detail

    def pull_timeline(self, full_name: str, number: int) -> Timeline:
        self._down()
        return Timeline(self._record(full_name, number).timeline())

    def pull_commits(self, full_name: str, number: int) -> list[Commit]:
        self._down()
        return list(self._record(full_name, number).commits)

    def pull_files(self, full_name: str, number: int) -> FileList:
        self._down()
        record = self._record(full_name, number)
        return record.ranges[(0, len(record.commits) - 1)]

    def review_threads(self, full_name: str, number: int) -> list[ReviewThread]:
        self._down()
        return list(self._record(full_name, number).threads)

    # ---- commits

    def commit_diff(self, full_name: str, sha: str) -> CommitDiff:
        self._down()
        record, index = self._locate(full_name, sha)
        return CommitDiff(record.commits[index], record.ranges[(index, index)])

    def compare_files(self, full_name: str, base_sha: str, head_sha: str) -> FileList:
        self._down()
        record, last = self._locate(full_name, head_sha)
        base = base_sha.strip().lower()
        # A base is the pull request's own base or one of its commits: commit i's parent is
        # the commit before it, so a base at position i starts the range at commit i.
        shas = [record.base_sha, *(commit.sha for commit in record.commits)]
        starts = [
            i for i, sha in enumerate(shas) if len(base) >= MIN_SHA_PREFIX and sha.startswith(base)
        ]
        if len(starts) != 1 or starts[0] > last + 1:
            raise NotFound(f"{base_sha}...{head_sha}")
        first = starts[0]
        if first == last + 1:
            return FileList(())
        return record.ranges[(first, last)]

    # ---- checks

    def commit_checks(self, full_name: str, sha: str) -> CommitChecks:
        self._down()
        record, index = self._locate(full_name, sha)
        return record.checks_at(record.commits[index].sha)

    def _record_with_check(self, full_name: str, check_id: int) -> PullRecord:
        for record in self._records_of(full_name):
            for checks in record.checks.values():
                if any(run.id == check_id for run in checks.runs):
                    return record
        raise NotFound(f"check {check_id}")

    def check_annotations(self, full_name: str, check_id: int) -> list[Annotation]:
        self._down()
        record = self._record_with_check(full_name, check_id)
        return list(record.annotations.get(check_id, ()))[:50]

    def job_steps(self, full_name: str, job_id: int) -> list[Step]:
        self._down()
        record = self._record_with_check(full_name, job_id)
        return list(record.steps.get(job_id, ()))

    def job_log(self, full_name: str, job_id: int) -> JobLog | None:
        self._down()
        record = self._record_with_check(full_name, job_id)
        log = record.logs.get(job_id)
        if log is None:
            return None
        return stamped_log(log, record.steps.get(job_id, ()))

    # ---- the lists

    def row_facts(self, full_name: str, count: int | None = None) -> RowFactsPage:
        self._down()
        repo = self._visible(full_name).info.full_name
        open_pulls = sorted(
            (p for p in self.pulls if p.repo == repo and p.state == "open"),
            key=lambda p: p.updated_at,
            reverse=True,
        )
        if count is not None:
            open_pulls = open_pulls[: max(count, 0)]
        facts = {}
        for info in open_pulls:
            record = self._record(repo, info.number)
            checks = record.checks_at(record.commits[-1].sha)
            failed, running, passed = tally(checks)
            facts[info.number] = RowFacts(
                number=info.number,
                head_sha=info.head_sha,
                checks=rollup(checks),
                failed=failed,
                running=running,
                passed=passed,
                review=review_decision(record),
                comments=record.detail.comments,
                additions=record.detail.additions,
                deletions=record.detail.deletions,
                people=participants(record),
            )
        return RowFactsPage(facts, full_name=repo, repo_id=self._visible(repo).info.github_id)

    # ---- images and videos

    def fetch_media(self, url: str, byte_range: str | None = None) -> Media:
        self._down()
        if self._media is None:
            raise NotFound(url)
        return self._media.open(url, byte_range)

    # ---- code

    def download_tarball(self, full_name: str, sha: str, max_bytes: int, out: BinaryIO) -> None:
        """The invented repositories have no files. Offline nothing asks: an autofill there is the
        stand-in's, which reads no code."""
        self._down()
        raise NotFound(f"{full_name}@{sha}: the fixtures have no files")
