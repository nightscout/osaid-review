"""What the Commits tab and the one-commit page show, worked out before the page is drawn.

Both draw the same row for a commit: its title, who wrote it and when, how its checks went, the
newest agentic test of it, and a link to it on github.com. The head commit's checks are counted
(the heading has them already); an older commit's checks are not read, the one glyph for how they
went comes from the pull request's conversation, which GitHub already summarises per commit.

Also here: the addresses inside one pull request's page, and the short names of commits, because
the three tabs that list commits must agree on both.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from django.utils import timezone

from accounts import repo_access
from github.gateway import COMMITTED, Commit
from runs.models import TestRun

from . import text
from .checks import FAILED, GLYPH, RUNNING, SKIPPED, WORDS, summarise
from .models import PullRequest
from .prdata import MIN_PREFIX, PullData

# What the stylesheet calls the outcomes of GitHub's per-commit rollup
_ROLLUP_GLYPH = {"success": "success", "failure": "failure", "pending": "running"}
_ROLLUP_WORD = {"success": "Passed", "failure": "Failed", "pending": "Running"}


def pr_link(pr: PullRequest, suffix: str = "", project: str = "", **params: str) -> str:
    """An address inside the pull request's page, keeping the project it was opened from."""
    query = {"project": project, **params} if project else params
    query = {key: value for key, value in query.items() if value}
    return f"{pr.path}{suffix}" + (f"?{urlencode(query)}" if query else "")


def short_shas(commits: Sequence[Commit]) -> dict[str, str]:
    """The name each commit goes by in addresses: its first seven characters, or all forty when
    two commits of the pull request share those."""
    seen = Counter(commit.sha[:MIN_PREFIX] for commit in commits)
    return {
        commit.sha: commit.sha[:MIN_PREFIX] if seen[commit.sha[:MIN_PREFIX]] == 1 else commit.sha
        for commit in commits
    }


def title_of(commit: Commit) -> str:
    return commit.message.split("\n", 1)[0].strip() or "(no message)"


def body_of(commit: Commit) -> str:
    return commit.message.partition("\n")[2].strip()


def who(commit: Commit) -> str:
    return commit.author_login or commit.author_name or "someone"


@dataclass(frozen=True)
class CiBit:
    glyph: str  # what the ci-* classes call it
    count: str  # "" for a lone glyph
    word: str  # for screen readers


@dataclass(frozen=True)
class CommitRow:
    commit: Commit
    short: str
    title: str
    who: str
    ago: str
    is_head: bool
    url: str  # this commit's page
    github_url: str
    ci: tuple[CiBit, ...]
    ci_url: str
    run: TestRun | None  # the newest agentic test at this commit
    older_url: str = ""  # the one-commit page's buttons ("" at either end)
    newer_url: str = ""


def _latest_runs(pr: PullRequest) -> dict[str, TestRun]:
    found: dict[str, TestRun] = {}
    runs = TestRun.objects.filter(pull_id=pr.pk).select_related("pull")
    for run in repo_access.current().visible(
        runs, project="project_key", strategy="strategy_key"
    ):  # newest first
        found.setdefault(run.head_sha_at_request, run)
    return found


def _head_ci(data: PullData) -> tuple[CiBit, ...] | None:
    checks = data.head_checks()
    if checks is None:
        return None
    summary = summarise(checks)
    bits = [
        CiBit("failure", str(summary.failed), WORDS[FAILED].lower()),
        CiBit("running", str(summary.running), WORDS[RUNNING].lower()),
        CiBit("success", str(summary.passed), "passed"),
        CiBit(GLYPH[SKIPPED], str(summary.skipped), "skipped"),
    ]
    return tuple(bit for bit in bits if bit.count != "0")


def _rollups(data: PullData) -> dict[str, str]:
    timeline = data.timeline()
    return {
        event.sha: event.checks
        for event in (timeline.events if timeline else ())
        if event.kind == COMMITTED and event.checks in _ROLLUP_GLYPH
    }


def commit_rows(
    pr: PullRequest, data: PullData, commits: Sequence[Commit], project: str
) -> list[CommitRow]:
    """A row for each commit, oldest first (the order GitHub sends them in)."""
    shorts = short_shas(commits)
    runs = _latest_runs(pr)
    rollups = _rollups(data)
    head_ci = _head_ci(data)
    rows = []
    for index, commit in enumerate(commits):
        is_head = commit.sha == pr.head_sha
        short = shorts[commit.sha]
        if is_head and head_ci is not None:
            ci = head_ci
        elif commit.sha in rollups:
            rollup = rollups[commit.sha]
            ci = (CiBit(_ROLLUP_GLYPH[rollup], "", _ROLLUP_WORD[rollup]),)
        else:
            ci = ()
        older = commits[index - 1] if index else None
        newer = commits[index + 1] if index + 1 < len(commits) else None
        rows.append(
            CommitRow(
                commit=commit,
                short=short,
                title=title_of(commit),
                who=who(commit),
                ago=text.ago(commit.committed_at),
                is_head=is_head,
                url=pr_link(pr, f"commits/{short}/", project),
                github_url=f"https://github.com/{pr.repo}/commit/{commit.sha}",
                ci=ci,
                ci_url=pr_link(pr, "checks/", project, sha="" if is_head else short),
                run=runs.get(commit.sha),
                older_url=pr_link(pr, f"commits/{shorts[older.sha]}/", project) if older else "",
                newer_url=pr_link(pr, f"commits/{shorts[newer.sha]}/", project) if newer else "",
            )
        )
    return rows


@dataclass(frozen=True)
class Day:
    heading: str
    key: str  # an id for the heading
    rows: tuple[CommitRow, ...]


def _heading(day: date) -> str:
    return f"Commits on {day.day} {day:%B %Y}"


def by_day(rows: Sequence[CommitRow]) -> list[Day]:
    """The rows grouped by the (local) day they were committed, newest day first and newest
    commit first within it."""
    days: dict[date, list[CommitRow]] = {}
    for row in sorted(rows, key=lambda r: r.commit.committed_at, reverse=True):
        days.setdefault(timezone.localtime(row.commit.committed_at).date(), []).append(row)
    return [
        Day(_heading(day), f"day-{day.isoformat()}", tuple(found)) for day, found in days.items()
    ]
