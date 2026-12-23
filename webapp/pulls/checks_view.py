"""What the Checks tab shows: one commit's checks in a list beside the one that is open.

The list groups checks by the workflow they belong to (commit statuses together under their own
heading). The open one shows how it went, and for a GitHub Actions job its steps, the annotations
it left on the code (linked to those lines on the Files changed tab), the errors at the end of its
log when it failed without an annotation that says why (as the side rail lists them), and once it
has finished, the end of its log with the error lines marked. Every annotation and error also
links to the line it was written on in the job's log on GitHub (pulls.joblog). Everything read
from GitHub is escaped here; the log is the one place markup is built by hand, line by line, from
escaped text.

The open check's steps, annotations and log are not saved with the page's own reads, so the first
look at it waits for GitHub. Where the page may leave them for later (`PullData.defers`), it is
drawn without them (`Detail.pending`, which says they are loading) unless they were read lately,
and the browser fetches the check's part again whole from pulls.pr_views.check_detail.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass

from django.utils.safestring import SafeString, mark_safe

from github.gateway import Annotation, CheckRun, Commit, Step
from osaid_review import timing

from . import failures, joblog, text
from .checks import FAILED, CheckItem, Summary, summarise, took
from .commits_view import pr_link, short_shas, title_of
from .files_view import github_link
from .joblog import LinkedError, LogLink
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
    url: str  # that line on the Files changed tab; "" for GitHub's own (path ".github"): no file
    message: str
    log: LogLink | None = None  # where it was written in the job's log


@dataclass(frozen=True)
class Detail:
    item: CheckItem
    meta: str
    link_url: str
    link_label: str
    steps: tuple[StepRow, ...]
    annotations: tuple[AnnotationLink, ...]
    annotations_heading: str
    errors: tuple[LinkedError, ...]  # from the log, when no annotation says why it failed
    errors_heading: str
    log_title: str
    log: SafeString  # "" when there is none to show
    pending: bool = False  # steps, annotations and log not read yet: the browser fetches them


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


def _errors_heading(count: int) -> str:
    return f"{count} error{'' if count == 1 else 's'} in the log"


def _detail(data: PullData, item: CheckItem, files_url: str) -> Detail:
    link_label = "Details ↗" if item.status else "Log on GitHub ↗"
    steps: tuple[StepRow, ...] = ()
    annotations: list[Annotation] = []
    errors: tuple[LinkedError, ...] = ()
    log_title, log = "", mark_safe("")
    where: joblog.Locator | None = None
    run: CheckRun | None = item.run
    if run is not None:
        done = run.status == "completed"
        if run.is_actions:
            found = data.steps(run.id, finished=done)
            steps = step_rows(found or ())
            if run.annotation_count:
                annotations = data.annotations(run.id, finished=done) or []
            whole = data.job_log(run.id, finished=True) if done else None
            end = joblog.tail(whole) if whole is not None else None
            if end is not None and end.text:
                failed = next((s for s in found or () if _step_state(s) == "failure"), None)
                log_title = f"End of the log of “{failed.name if failed else run.name}”"
                log = log_html(end.text)
            where = joblog.Locator(joblog.job_page(data.repo, run), found, annotations, whole)
            # as the side rail does: the log's errors when no annotation says why it failed
            if (
                item.outcome == FAILED
                and end is not None
                and not failures.from_annotations(annotations)
            ):
                errors = where.errors(failures.from_log(end.text, end.start))
        elif run.annotation_count:
            annotations = data.annotations(run.id, finished=done) or []
    links = tuple(
        AnnotationLink(
            f"{a.path}:{a.start_line}",
            ""
            if a.path == joblog.RUNNER_PATH
            else f"{files_url}#{file_anchor(a.path)}-R{a.start_line}",
            a.message,
            where.link_or_fallback(a) if where else None,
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
        errors=errors,
        errors_heading=_errors_heading(len(errors)) if errors else "",
        log_title=log_title,
        log=log,
    )


def _detail_or_pending(data: PullData, item: CheckItem, files_url: str, defer: bool) -> Detail:
    if not defer:
        return _detail(data, item, files_url)
    before = data.deferred
    with data.cached_only():
        detail = _detail(data, item, files_url)
    if data.deferred == before:
        return detail
    empty = mark_safe("")
    return Detail(
        item, _meta(item), detail.link_url, detail.link_label, (), (), "", (), "", "", empty, True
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


@timing.timed("checks_page")
def build_checks(
    pr: PullRequest,
    data: PullData,
    project: str,
    prefix: str,
    wanted_key: str,
    *,
    defer: bool = False,
) -> ChecksPage | None:
    """None when `prefix` is not a commit of the pull request. With `defer`, the open check's
    details are `pending` unless they were read lately."""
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
    detail = _detail_or_pending(data, selected, files_url, defer)
    return ChecksPage(
        options, summary, _groups(summary, url_for), detail, github_link(summary.approval_url)
    )
