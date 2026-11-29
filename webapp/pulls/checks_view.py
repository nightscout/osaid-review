"""What the Checks tab shows: one commit's checks in a list beside the one that is open.

The list groups checks by the workflow they belong to (commit statuses together under their own
heading). The open one shows how it went, and for a GitHub Actions job its steps, the annotations
it left on the code (linked to those lines on the Files changed tab) and, once it has finished,
the end of its log with the error lines marked. Everything read from GitHub is escaped here; the
log is the one place markup is built by hand, line by line, from escaped text.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass

from django.utils.safestring import SafeString, mark_safe

from github.gateway import Annotation, CheckRun, Commit, Step

from . import text
from .checks import CheckItem, Summary, summarise, took
from .commits_view import pr_link, short_shas, title_of
from .files_view import github_link
from .models import PullRequest
from .prdata import PullData
from .render.tree import file_anchor

STATUS_GROUP = "Commit statuses"
NO_WORKFLOW_GROUP = "Other checks"

_STEP_MARKS = {
    "success": "✓",
    "failure": "✕",
    "skipped": "\u2013",
    "in_progress": "◐",
    "queued": "◌",
}
_ANNOTATION_NOUNS = {"failure": "error", "warning": "warning", "notice": "notice"}


@dataclass(frozen=True)
class NavItem:
    item: CheckItem
    url: str
    here: bool


@dataclass(frozen=True)
class NavGroup:
    title: str
    items: tuple[NavItem, ...]


@dataclass(frozen=True)
class StepRow:
    css: str  # the stylesheet's step-* name
    mark: str
    name: str
    note: str


@dataclass(frozen=True)
class AnnotationLink:
    label: str  # "path:line"
    url: str
    message: str


@dataclass(frozen=True)
class Detail:
    item: CheckItem
    meta: str
    link_url: str
    link_label: str
    steps: tuple[StepRow, ...]
    annotations: tuple[AnnotationLink, ...]
    annotations_heading: str
    log_title: str
    log: SafeString  # "" when there is none to show


@dataclass(frozen=True)
class CommitOption:
    value: str
    label: str
    selected: bool


@dataclass(frozen=True)
class ChecksPage:
    options: tuple[CommitOption, ...]
    summary: Summary | None
    groups: tuple[NavGroup, ...]
    detail: Detail | None
    approval_url: str


def log_html(raw: str) -> SafeString:
    """The log's lines, escaped, with each line that mentions an error in `log-err`."""
    lines = []
    for line in raw.splitlines():
        shown = html.escape(line)
        if "error" in line.lower():  # which also takes in "##[error]"
            shown = f'<span class="log-err">{shown}</span>'
        lines.append(shown)
    return mark_safe("\n".join(lines))  # noqa: S308 (every line is escaped above)


def _step_state(step: Step) -> str:
    if step.status != "completed":
        return "in_progress" if step.status == "in_progress" else "queued"
    if step.conclusion == "success":
        return "success"
    if step.conclusion in ("skipped", "neutral"):
        return "skipped"
    return "failure"


def step_rows(steps: Sequence[Step]) -> tuple[StepRow, ...]:
    rows = []
    for step in sorted(steps, key=lambda s: s.number):
        state = _step_state(step)
        note = "skipped" if state == "skipped" else took(step.started_at, step.completed_at)
        rows.append(StepRow(f"step-{state}", _STEP_MARKS[state], step.name, note))
    return tuple(rows)


def _heading(annotations: Sequence[Annotation]) -> str:
    counts: dict[str, int] = {}
    for annotation in annotations:
        counts[annotation.level] = counts.get(annotation.level, 0) + 1
    parts = []
    for level, noun in _ANNOTATION_NOUNS.items():
        if count := counts.get(level, 0):
            parts.append(f"{count} {noun}{'' if count == 1 else 's'}")
    return ", ".join(parts) or f"{len(annotations)} annotations"


def _meta(item: CheckItem) -> str:
    run = item.run
    if run is None:  # a commit status
        stamp = item.status.updated_at if item.status else None
        return f"commit status, {text.ago(stamp)}" if stamp else "commit status"
    if run.status != "completed":
        return f"{item.took} so far" if item.took else ""
    when = text.ago(run.completed_at) if run.completed_at else ""
    return ", ".join(part for part in (item.took, when) if part)


def _detail(data: PullData, item: CheckItem, files_url: str) -> Detail:
    link_label = "Details ↗" if item.status else "Log on GitHub ↗"
    steps: tuple[StepRow, ...] = ()
    annotations: list[Annotation] = []
    log_title, log = "", mark_safe("")
    run: CheckRun | None = item.run
    if run is not None:
        done = run.status == "completed"
        if run.is_actions:
            found = data.steps(run.id)
            steps = step_rows(found or ())
            if run.annotation_count:
                annotations = data.annotations(run.id, finished=done) or []
            if done and (tail := data.log_tail(run.id, finished=True)):
                failed = next((s for s in found or () if _step_state(s) == "failure"), None)
                log_title = f"End of the log of “{failed.name if failed else run.name}”"
                log = log_html(tail)
        elif run.annotation_count:
            annotations = data.annotations(run.id, finished=done) or []
    links = tuple(
        AnnotationLink(
            f"{a.path}:{a.start_line}",
            f"{files_url}#{file_anchor(a.path)}-R{a.start_line}",
            a.message,
        )
        for a in annotations
    )
    return Detail(
        item=item,
        meta=_meta(item),
        link_url=item.github_url,
        link_label=link_label,
        steps=steps,
        annotations=links,
        annotations_heading=_heading(annotations) if annotations else "",
        log_title=log_title,
        log=log,
    )


def _default(summary: Summary) -> CheckItem:
    """The first failed check, else the first running one, else the first."""
    for outcome in ("failure", "running"):
        for item in summary.items:
            if item.outcome == outcome:
                return item
    return summary.items[0]


def _groups(summary: Summary, url_for) -> tuple[NavGroup, ...]:
    """The checks by workflow in the order the first of each appears (failed ones lead), with
    commit statuses last."""
    titles: dict[str, list[CheckItem]] = {}
    for item in summary.items:
        if item.status is None:
            titles.setdefault(item.workflow or NO_WORKFLOW_GROUP, []).append(item)
    statuses = [item for item in summary.items if item.status is not None]
    if statuses:
        titles[STATUS_GROUP] = statuses
    return tuple(
        NavGroup(title, tuple(url_for(item) for item in items)) for title, items in titles.items()
    )


def _option_label(commit: Commit, short: str, pr: PullRequest) -> str:
    head = " (head)" if commit.sha == pr.head_sha else ""
    return f"{short}{head} {title_of(commit)}"


def build_checks(
    pr: PullRequest, data: PullData, project: str, prefix: str, wanted_key: str
) -> ChecksPage | None:
    """None when `prefix` is not a commit of the pull request."""
    found = data.find_commit(prefix) if prefix else None
    commits = data.commits() or []
    if prefix and found is None and not (data.unavailable and not commits):
        return None  # (with the commits unreadable nothing can be checked: the head is shown)
    shorts = short_shas(commits)
    sha = found.sha if found else pr.head_sha
    short = shorts.get(sha, sha[:7])
    is_head = sha == pr.head_sha

    options = tuple(
        CommitOption(
            value=shorts[commit.sha],
            label=_option_label(commit, shorts[commit.sha], pr),
            selected=commit.sha == sha,
        )
        for commit in reversed(commits)
    ) or (CommitOption(pr.head_sha[:7], f"{pr.head_sha[:7]} (head)", True),)

    checks = data.checks(sha)
    summary = summarise(checks) if checks is not None else None
    if summary is None or not summary.items:
        return ChecksPage(
            options, summary, (), None, github_link(summary.approval_url) if summary else ""
        )

    selected = summary.find(wanted_key) or _default(summary)

    def url_for(item: CheckItem) -> NavItem:
        url = pr_link(pr, "checks/", project, sha="" if is_head else short, check=item.key)
        return NavItem(item, url, item is selected)

    files_url = pr_link(pr, "files/", project, commits="" if is_head else short)
    detail = _detail(data, selected, files_url)
    return ChecksPage(
        options, summary, _groups(summary, url_for), detail, github_link(summary.approval_url)
    )
