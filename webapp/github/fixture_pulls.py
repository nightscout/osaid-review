"""The pull request page's reads (`PullReads`), answered from invented data with no network.

`FixturePullReads` is mixed into `FixtureGateway`, which supplies `pulls`, `_down()` and
`_visible()`. A pull request's history comes from one of two places: a hand-written one in
fixtures/github_pulls.toml (fixture_hand.py), or one invented from its name (fixture_synth.py).
Either way it is built on first use and kept, so a gateway answers the same thing every time.
The reads fail like the real ones do: an outage raises GitHubUnavailable, and anything that is
not there, or is in a repository the app cannot read, raises NotFound.
"""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .fixture_hand import build_hand_record
from .fixture_media import FixtureMedia
from .fixture_records import PullRecord, rollup, tally
from .fixture_synth import synthesize_record
from .gateway import (
    COMMENT,
    REVIEW,
    Annotation,
    Commit,
    CommitChecks,
    CommitDiff,
    FileList,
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


def _key(repo: str, number: int) -> str:
    return f"{repo}#{number}".lower()


def _index_by_pull(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["pull"].lower(), []).append(row)
    return out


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
    author = record.info.author_login.lower()
    stance: dict[str, str] = {}
    first: dict[str, datetime] = {}
    for event in sorted(record.events, key=lambda e: e.at):
        if event.kind not in (REVIEW, COMMENT) or event.actor_is_bot or not event.actor:
            continue
        if event.actor.lower() == author:
            continue
        first.setdefault(event.actor, event.at)
        if event.review_state in ("approved", "changes_requested"):
            stance[event.actor] = event.review_state
        elif event.review_state == "dismissed":
            stance.pop(event.actor, None)
    ordered = sorted(first, key=lambda login: (login not in stance, first[login]))
    return tuple(Participant(login, stance.get(login, "commented")) for login in ordered)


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

    def job_log_tail(self, full_name: str, job_id: int, max_lines: int = 80) -> str | None:
        self._down()
        record = self._record_with_check(full_name, job_id)
        log = record.logs.get(job_id)
        if log is None:
            return None
        lines = log.split("\n")
        return "\n".join(lines[-max_lines:] if max_lines > 0 else [])

    # ---- the lists

    def row_facts(self, full_name: str) -> RowFactsPage:
        self._down()
        repo = self._visible(full_name).info.full_name
        open_pulls = sorted(
            (p for p in self.pulls if p.repo == repo and p.state == "open"),
            key=lambda p: p.updated_at,
            reverse=True,
        )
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
        return RowFactsPage(facts)

    # ---- images and videos

    def fetch_media(self, url: str, byte_range: str | None = None) -> Media:
        self._down()
        if self._media is None:
            raise NotFound(url)
        return self._media.open(url, byte_range)
