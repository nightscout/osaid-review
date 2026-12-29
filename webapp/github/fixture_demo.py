# ruff: noqa: S311  (the random numbers only pick invented text)
"""Sets what would otherwise be invented from a fixture pull request's name: the checks of its head
commit, who reviewed or commented, and a large diff. A pull request's `shape` table in the fixture
data says which (fixtures/github_demo.toml lists the values)."""

import random
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from .fixture_records import PullRecord, body_to_html, stable_number
from .fixture_synth import _commit_checks
from .gateway import COMMENT, REVIEW, CommitChecks, FileChange, FileList, TimelineEvent

CHECKS = ("passed", "failed", "running", "queued", "none", "awaiting")
REVIEW_STATES = ("approved", "changes_requested", "commented", "dismissed", "comment")


def shaped(record: PullRecord, shape: dict[str, Any], now: datetime) -> PullRecord:
    if "checks" in shape:
        record = _with_checks(record, shape["checks"], now)
    record = _with_reviews(record, shape.get("reviews", []))
    if "diff" in shape:
        record = _with_diff(record, *shape["diff"])
    return record


def _with_checks(record: PullRecord, wanted: str, now: datetime) -> PullRecord:
    info, head = record.detail.info, record.commits[-1].sha
    if wanted not in CHECKS:
        raise ImproperlyConfigured(f"{info.repo}#{info.number}: checks {wanted!r}.")
    checks, annotations, steps, logs = (
        dict(record.checks),
        dict(record.annotations),
        dict(record.steps),
        dict(record.logs),
    )
    checks.pop(head, None)
    if wanted == "awaiting":
        url = f"{info.html_url}/checks"
        checks[head] = CommitChecks(head, (), (), awaiting_approval=2, approval_url=url)
    elif wanted != "none":
        rng = random.Random(f"{info.repo}#{info.number}/shape")
        made = _commit_checks(
            rng,
            info,
            head,
            "running" if wanted == "queued" else wanted,
            info.updated_at - timedelta(minutes=30),
            now,
            ("README.md", 1),
            1,
        )
        if wanted == "queued":
            waiting = tuple(
                replace(
                    run,
                    status="queued",
                    conclusion="",
                    started_at=None,
                    completed_at=None,
                    annotation_count=0,
                )
                for run in made.checks.runs
            )
            checks[head] = CommitChecks(head, waiting, ())
        else:
            checks[head] = made.checks
            annotations |= made.annotations
            steps |= made.steps
            logs |= made.logs
    return replace(record, checks=checks, annotations=annotations, steps=steps, logs=logs)


def _with_reviews(record: PullRecord, reviews: list[list[str]]) -> PullRecord:
    info = record.detail.info
    events = [e for e in record.events if e.kind not in (COMMENT, REVIEW)]
    for position, (actor, state) in enumerate(reviews):
        if state not in REVIEW_STATES:
            raise ImproperlyConfigured(f"{info.repo}#{info.number}: review {state!r}.")
        number = stable_number(info.repo, info.number, position, actor)
        said = state == "comment"
        events.append(
            TimelineEvent(
                COMMENT if said else REVIEW,
                info.updated_at - timedelta(minutes=len(reviews) - position),
                actor=actor,
                body_html=body_to_html("An invented remark."),
                html_url=f"{info.html_url}#issuecomment-{number}",
                review_state="" if said else state,
            )
        )
    comments = sum(e.kind == COMMENT for e in events)
    return replace(
        record,
        events=tuple(events),
        threads=(),
        detail=replace(record.detail, comments=comments),
    )


def _with_diff(record: PullRecord, additions: int, deletions: int) -> PullRecord:
    """One more file, too large for its patch to be given (as GitHub leaves it out), bringing the
    totals to those asked for."""
    last = len(record.commits) - 1
    ranges = dict(record.ranges)
    for key, files in record.ranges.items():
        if key[1] != last:
            continue
        more = FileChange(
            "Generated/ExampleStrings.swift",
            "",
            "modified",
            additions - sum(f.additions for f in files.files),
            deletions - sum(f.deletions for f in files.files),
            None,
        )
        ranges[key] = FileList((*files.files, more))
    detail = replace(
        record.detail,
        additions=additions,
        deletions=deletions,
        changed_files=record.detail.changed_files + 1,
    )
    return replace(record, ranges=ranges, detail=detail)
