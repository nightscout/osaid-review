# ruff: noqa: E501  (the markup reads better one element to a line)
"""The Files changed layout (a tree of files beside their diffs), for the Files changed tab and
the one-commit page.

A pull request can change hundreds of files with thousands of lines each, so everything heavy is
built here as text rather than repeated over in a template: the tree, every diff row, and the
notes placed under the lines they are about (what CI said about a line, what reviewers wrote on
it). Everything that came from outside is escaped on the way in. The only markup let through
unescaped is `clean_html`'s output (a review comment's body) and the rows `parse_patch` made.

Where the notes go depends on what is being looked at. The whole pull request shows the CI
annotations of the head commit and the conversations still on the current diff. One commit, or a
range, shows the annotations of its last commit and the conversations written on any of its
commits, each at the line it was written on. A note whose line is not in the diff (the file is
shown without a patch, the line is outside the hunks, or the conversation has no line any more)
is listed at the top of that file instead of being dropped.
"""

import html
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from django.utils.html import strip_tags
from django.utils.safestring import SafeString, mark_safe

from github.gateway import Commit, FileChange, FileList, ReviewThread
from osaid_review import timing
from registry import get_registry

from . import text
from .checks import summarise
from .commits_view import pr_link, title_of, who
from .models import PullRequest
from .prdata import PullData
from .render.diff import ADD, DEL, NOTE, LineBudget, Row, parse_patch
from .render.sanitize import clean_html
from .render.tree import Node, build_tree, is_test_path

MAX_CHECKS_WITH_NOTES = 10  # checks whose annotations are read for one page
SHOWN_LEVELS = ("failure", "warning")
MAX_DEPTH_CLASS = 6  # the stylesheet indents folders this far

_ICON_SYMBOL = {
    "added": "i-file-added",
    "modified": "i-file-modified",
    "removed": "i-file-removed",
    "renamed": "i-file-modified",
}
_ICON_WORD = {"added": "Added", "modified": "Modified", "removed": "Deleted", "renamed": "Renamed"}
_WHITESPACE = re.compile(r"\s+")


def _esc(value: object) -> str:
    return html.escape(str(value))


def _safe(markup: str) -> SafeString:
    return mark_safe(markup)  # noqa: S308 (built here from escaped pieces)


def icon(symbol: str, css: str = "", label: str = "") -> str:
    title = f"<title>{_esc(label)}</title>" if label else ""
    hidden = "" if label else ' aria-hidden="true"'
    return f'<svg class="ico {css}"{hidden}>{title}<use href="#{symbol}"/></svg>'


def github_link(url: str) -> str:
    """`url` if it is an address on github.com, else "": a link GitHub's data names is only
    followed when it goes to GitHub."""
    return url if url.startswith("https://github.com/") else ""


# ---------------------------------------------------------------- what is placed on the lines


@dataclass(frozen=True)
class Note:
    """What CI said about one line."""

    path: str
    line: int
    level: str
    check: str
    message: str


def ci_notes(data: PullData, sha: str) -> list[Note]:
    """The failed and warning annotations of the checks at `sha` (the first ten checks that have
    any, the failed ones first)."""
    checks = data.checks(sha)
    if checks is None:
        return []
    found: list[Note] = []
    runs = [i.run for i in summarise(checks).items if i.run and i.run.annotation_count > 0]
    for run in runs[:MAX_CHECKS_WITH_NOTES]:
        for annotation in data.annotations(run.id, finished=run.status == "completed") or []:
            if annotation.level in SHOWN_LEVELS:
                found.append(
                    Note(
                        annotation.path,
                        annotation.start_line,
                        annotation.level,
                        run.name,
                        annotation.message,
                    )
                )
    return found


def _note_box(note: Note, *, with_line: bool) -> str:
    glyph = "failure" if note.level == "failure" else "waiting"
    where = f' <span class="mono">line {note.line}</span>' if with_line else ""
    return (
        f'<div class="inline-box inline-annot"><span class="ci ci-{glyph}">{_esc(note.check)}</span>'
        f"{where} {_esc(note.message)}</div>"
    )


def _snippet(body_html: str) -> str:
    plain = html.unescape(strip_tags(str(clean_html(body_html))))
    plain = _WHITESPACE.sub(" ", plain).strip()
    return plain if len(plain) <= 100 else plain[:99].rstrip() + "…"


def _thread_box(thread: ReviewThread) -> str:
    comments = "".join(
        f'<div class="inline-c"><p class="inline-who"><strong>{_esc(c.author)}</strong> '
        f'<span class="muted">{_esc(text.ago(c.created_at))}</span></p>{clean_html(c.body_html)}</div>'
        for c in thread.comments
    )
    link = github_link(thread.html_url)
    word = "Open" if thread.resolved else "Reply"
    foot = (
        f'<p class="inline-foot"><a href="{_esc(link)}" target="_blank" rel="noopener noreferrer">'
        f"{word} on GitHub ↗</a></p>"
        if link
        else ""
    )
    if thread.resolved:
        first = thread.comments[0]
        return (
            '<details class="inline-box inline-resolved"><summary><span class="tag">Resolved</span> '
            f"<strong>{_esc(first.author)}</strong> {_esc(_snippet(first.body_html))}</summary>"
            f"{comments}{foot}</details>"
        )
    return f'<div class="inline-box">{comments}{foot}</div>'


@dataclass(frozen=True)
class Item:
    """One box to put in a file's diff: a CI annotation or a review conversation."""

    box: str  # the box itself
    listed: str  # the same box as it reads when listed away from its line
    row_id: str = ""  # a conversation's anchor


@dataclass
class _Placed:
    """What goes under the lines of one file (or, if a line is not there, above them all)."""

    at: dict[tuple[str, int], list[Item]] = field(default_factory=dict)  # ("R"|"L", line)
    items: list[Item] = field(default_factory=list)
    comments: int = 0
    errors: int = 0


def _thread_spot(
    thread: ReviewThread, *, written_on: bool, shown_at: str = ""
) -> tuple[str, int] | None:
    """The line a conversation goes under, or None to list it at the top of its file.

    For the whole pull request, `line` is its place in the current diff. For one commit or a
    range, `original_line` counts lines of the file at the commit it was written on, which is
    the right side of the diff shown only when that commit is the last one shown (`shown_at`);
    a left-side line counts in a base that is not this diff's. Anything else is listed."""
    if not written_on:
        line = thread.line
    elif thread.commit_sha == shown_at and thread.side != "LEFT":
        line = thread.original_line
    else:
        return None
    if line is None:
        return None
    return ("L" if thread.side == "LEFT" else "R", line)


def place_notes(
    paths: Sequence[str],
    notes: Sequence[Note],
    threads: Sequence[ReviewThread],
    *,
    written_on: bool,
    shown_at: str = "",
) -> dict[str, _Placed]:
    """The boxes of each file, by the line each belongs under. The file's diff then puts each
    where its line is, and lists the ones whose line it does not have. `shown_at` is the last
    commit of a one-commit or range view (see `_thread_spot`)."""
    placed = {path: _Placed() for path in paths}
    for note in notes:
        if note.path in placed:
            where = placed[note.path]
            item = Item(_note_box(note, with_line=False), _note_box(note, with_line=True))
            where.errors += 1
            where.items.append(item)
            where.at.setdefault(("R", note.line), []).append(item)
    for number, thread in enumerate((t for t in threads if t.path in placed), start=1):
        where = placed[thread.path]
        box = _thread_box(thread)
        item = Item(box, box, f"thread-{number}")
        where.comments += len(thread.comments)
        where.items.append(item)
        spot = _thread_spot(thread, written_on=written_on, shown_at=shown_at)
        if spot is not None:
            where.at.setdefault(spot, []).append(item)
    return placed


def _inline_row(item: Item) -> str:
    row_id = f' id="{item.row_id}"' if item.row_id else ""
    return f'<tr class="inline"{row_id}><td colspan="3">{item.box}</td></tr>'


# ---------------------------------------------------------------- the diff table


def _table(
    hunks: Sequence[tuple[str, Sequence[Row]]], anchor: str, placed: _Placed
) -> tuple[str, set[int]]:
    """The table's rows as text, and which items (by `id()`) found their line."""
    out: list[str] = []
    waiting = {spot: list(items) for spot, items in placed.at.items()}
    used: set[int] = set()
    for header, rows in hunks:
        if header:
            out.append(
                '<tr class="hunk"><td class="num"></td><td class="num"></td>'
                f'<td class="code">{_esc(header)}</td></tr>'
            )
        for row in rows:
            if row.kind == NOTE:
                out.append(
                    '<tr class="note"><td class="num"></td><td class="num"></td>'
                    f'<td class="code">{row.html}</td></tr>'
                )
                continue
            css = f' class="{row.kind}"' if row.kind in (ADD, DEL) else ""
            row_id = f"{anchor}-L{row.old}" if row.kind == DEL else f"{anchor}-R{row.new}"
            old = "" if row.old is None else row.old
            new = "" if row.new is None else row.new
            out.append(
                f'<tr{css} id="{row_id}"><td class="num">{old}</td><td class="num">{new}</td>'
                f'<td class="code">{row.html}</td></tr>'
            )
            spots = [("R", row.new)] if row.new is not None else []
            spots += [("L", row.old)] if row.old is not None and row.kind != ADD else []
            for spot in spots:
                for item in waiting.pop(spot, []):
                    used.add(id(item))
                    out.append(_inline_row(item))
    return "\n".join(out), used


@dataclass(frozen=True)
class FileSection:
    anchor: str
    label: str  # the path, or "old → new" for a rename
    icon: SafeString
    additions: int
    deletions: int
    view_url: str  # the file on github.com, "" when there is none to view
    table: SafeString  # "" when no diff is shown
    loose: SafeString  # notes whose line is not in the diff
    github_diff_url: str


@dataclass(frozen=True)
class DiffView:
    tree: SafeString
    sections: tuple[FileSection, ...]
    file_count: int
    additions: int
    deletions: int
    incomplete: bool


def _flatten(nodes: Sequence[Node]) -> Iterator[tuple[Node, FileChange]]:
    for node in nodes:
        if node.file is not None:
            yield node, node.file
        else:
            yield from _flatten(node.children)


def _tree_html(
    nodes: Sequence[Node], depth: int, placed: dict[str, _Placed], tests: Sequence[str]
) -> str:
    out = []
    level = f"d{min(depth, MAX_DEPTH_CLASS)}"
    for node in nodes:
        if node.file is None:
            out.append(
                f'<li class="ft-dir"><details open><summary class="ft-row {level}">'
                f'{icon("i-chev", "ft-chev")}{icon("i-folder", "ft-folder")}<span class="ft-name">{_esc(node.name)}</span></summary>'
                f"<ul>{_tree_html(node.children, depth + 1, placed, tests)}</ul></details></li>"
            )
            continue
        found = placed[node.path]
        badges = ""
        if found.comments:
            badges += (
                f'<span class="ft-badge">{icon("i-comment", "ft-cmt")}{found.comments}'
                '<span class="sr-only"> comments</span></span>'
            )
        if found.errors:
            badges += f'<span class="ft-badge ci ci-failure">{found.errors}<span class="sr-only"> CI errors</span></span>'
        nontest = 0 if is_test_path(node.path, tests) else 1
        out.append(
            f'<li class="ft-file" data-path="{_esc(node.path)}" data-errors="{found.errors}" '
            f'data-comments="{found.comments}" data-nontest="{nontest}">'
            f'<a class="ft-row {level}" href="#{node.anchor}" data-spy-link title="{_esc(node.path)}">'
            f'<span class="ft-pad"></span>{icon(_ICON_SYMBOL[node.icon], "ft-st ft-" + node.icon, _ICON_WORD[node.icon])}'
            f'<span class="ft-name">{_esc(node.name)}</span><span class="ft-badges">{badges}</span></a></li>'
        )
    return "".join(out)


@timing.timed("diff")
def build_diff(
    pr: PullRequest,
    data: PullData,
    project_keys: Sequence[str],
    files: FileList,
    *,
    notes_at: str,
    threads_on: frozenset[str] | None,
    view_at: str,
    github_diff_url: str,
) -> DiffView:
    """Everything the layout draws for `files`.

    `notes_at` is the commit whose CI annotations are shown. `threads_on` is None for the whole
    pull request (conversations still on its current diff) or the commits whose conversations
    are shown, each where it was written. `view_at` is the commit "View file" links go to."""
    tests = get_registry().test_patterns_for_projects(project_keys)
    threads = data.threads() or []
    if threads_on is None:
        wanted = [t for t in threads if not t.outdated]
    else:
        wanted = [t for t in threads if t.commit_sha in threads_on]
    changes = list(files.files)
    tree = build_tree(changes)
    leaves = list(_flatten(tree))
    placed = place_notes(
        [c.path for c in changes],
        ci_notes(data, notes_at),
        wanted,
        written_on=threads_on is not None,
        shown_at=view_at,
    )
    budget = LineBudget()
    sections = []
    for leaf, change in leaves:
        sections.append(
            _section(pr, change, leaf, placed[change.path], budget, view_at, github_diff_url)
        )
    return DiffView(
        tree=_safe(f"<ul>{_tree_html(tree, 0, placed, tests)}</ul>") if tree else _safe(""),
        sections=tuple(sections),
        file_count=len(changes),
        additions=sum(c.additions for c in changes),
        deletions=sum(c.deletions for c in changes),
        incomplete=not files.complete,
    )


def _section(
    pr: PullRequest,
    change: FileChange,
    leaf: Node,
    placed: _Placed,
    budget: LineBudget,
    view_at: str,
    github_diff_url: str,
) -> FileSection:
    table, used = "", set()
    if change.patch:
        hunks = parse_patch(change.patch, change.path, budget=budget)
        table, used = _table([(h.header, h.rows) for h in hunks], leaf.anchor, placed)
    loose = "".join(item.listed for item in placed.items if id(item) not in used)
    label = f"{change.previous_path} → {change.path}" if change.previous_path else change.path
    view = f"https://github.com/{pr.repo}/blob/{view_at}/{quote(change.path)}"
    return FileSection(
        anchor=leaf.anchor,
        label=label,
        icon=_safe(icon(_ICON_SYMBOL[leaf.icon], "ft-st ft-" + leaf.icon, _ICON_WORD[leaf.icon])),
        additions=change.additions,
        deletions=change.deletions,
        view_url="" if change.status == "removed" else view,
        table=_safe(table),
        loose=_safe(loose),
        github_diff_url=github_diff_url,
    )


# ---------------------------------------------------------------- which commits are shown


@dataclass(frozen=True)
class Selection:
    """The commits the Files changed tab shows the changes of: all of them, one, or a run."""

    kind: str  # "all" | "one" | "range"
    first: Commit | None = None  # oldest of the selection
    last: Commit | None = None  # newest of the selection
    shas: frozenset[str] = frozenset()


ALL = Selection("all")


def parse_selection(raw: str, commits: Sequence[Commit], data: PullData) -> Selection | None:
    """`?commits=` as a selection: nothing (all), one commit, or `a..b` in either order. None
    when it names something that is not a commit of the pull request."""
    raw = raw.strip()
    if not raw:
        return ALL
    start, dots, end = raw.partition("..")
    one = data.find_commit(start)
    other = data.find_commit(end) if dots else one
    if one is None or other is None:
        return None
    order = {commit.sha: index for index, commit in enumerate(commits)}
    first, last = sorted((one, other), key=lambda commit: order[commit.sha])
    chosen = commits[order[first.sha] : order[last.sha] + 1]
    kind = "one" if first.sha == last.sha else "range"
    return Selection(kind, first, last, frozenset(commit.sha for commit in chosen))


@dataclass(frozen=True)
class PickOption:
    short: str
    title: str
    meta: str
    url: str
    here: bool


@dataclass(frozen=True)
class Picker:
    kind: str
    current: str  # "all", a commit's name, or "a..b": what app.js starts a range from
    count: int  # commits in the selection
    first: str  # names of the selection's ends
    last: str
    title: str  # the title of a lone commit
    all_url: str
    options: tuple[PickOption, ...]  # oldest first, as the picker's shift-click expects


def build_picker(
    pr: PullRequest,
    commits: Sequence[Commit],
    selection: Selection,
    shorts: dict[str, str],
    project: str,
) -> Picker:
    options = tuple(
        PickOption(
            short=shorts[commit.sha],
            title=title_of(commit),
            meta=f"{who(commit)}, {text.ago(commit.committed_at)}",
            url=pr_link(pr, "files/", project, commits=shorts[commit.sha]),
            here=selection.kind == "all" or commit.sha in selection.shas,
        )
        for commit in commits
    )
    first = shorts[selection.first.sha] if selection.first else ""
    last = shorts[selection.last.sha] if selection.last else ""
    current = {"all": "all", "one": first, "range": f"{first}..{last}"}[selection.kind]
    return Picker(
        kind=selection.kind,
        current=current,
        count=len(selection.shas) or len(commits),
        first=first,
        last=last,
        title=title_of(selection.first) if selection.first else "",
        all_url=pr_link(pr, "files/", project),
        options=options,
    )
