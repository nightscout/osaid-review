"""Reading GitHub's unified diffs and colouring the code in them.

GitHub sends each file's change as `patch`: hunks of context, added and deleted lines. This turns
one into rows a template can lay out as a table, each with its line numbers on both sides and its
code already highlighted by Pygments.

Highlighting is done a hunk's side at a time (all the old lines together, all the new lines
together), so a string or comment that runs over several lines is coloured on every one of them.
The language comes from the file's name only; guessing from the content is slow and wrong often
enough to be worse than plain text. Every piece of text is escaped here. Highlighting is capped
(see LineBudget) because a pull request can change a hundred thousand lines, and a patch can be
anything: nothing in this module raises on a malformed one.
"""

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.utils.safestring import SafeString, mark_safe
from pygments.lexer import Lexer
from pygments.lexers import TextLexer, get_lexer_for_filename
from pygments.token import STANDARD_TYPES, _TokenType
from pygments.util import ClassNotFound

CTX, ADD, DEL, NOTE = "ctx", "add", "del", "note"

PAGE_LINES = 20_000  # highlighted lines on one page, over all its files
FILE_LINES = 5_000  # highlighted lines of one file
HUNK_CHARS = 200_000  # a hunk with more text than this is shown plain

_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# What a full `git diff` writes before its first hunk; GitHub's `patch` has none of it
_FILE_HEADER = ("diff ", "index ", "--- ", "+++ ", "old mode", "new mode", "similarity ", "rename ")


@dataclass
class LineBudget:
    """How many lines may still be highlighted. One budget per page; each file is `parse_patch`ed
    with it, which also applies the per-file cap. Rows past a cap are plain escaped text."""

    page_lines: int = PAGE_LINES
    file_lines: int = FILE_LINES
    _file_used: int = 0

    def start_file(self) -> None:
        self._file_used = 0

    def take(self, lines: int) -> bool:
        """Spend `lines` if the page and the file both have that many left."""
        if lines > self.page_lines or self._file_used + lines > self.file_lines:
            return False
        self.page_lines -= lines
        self._file_used += lines
        return True


@dataclass(frozen=True)
class Row:
    kind: str  # ctx | add | del | note
    old: int | None  # line number in the old file; None for an added line and a note
    new: int | None  # line number in the new file; None for a deleted line and a note
    html: SafeString  # the code, escaped and (within the budget) highlighted


@dataclass(frozen=True)
class Hunk:
    header: str  # the "@@ -1,4 +1,5 @@ context" line, as written
    rows: tuple[Row, ...]


# ---------------------------------------------------------------- highlighting


def lexer_for(path: str) -> Lexer:
    """The lexer for a file name; plain text when Pygments knows none. Never guesses from content,
    and keeps blank lines at the ends so lines still line up with the diff's."""
    try:
        return get_lexer_for_filename(path, stripnl=False)
    except ClassNotFound:
        return TextLexer(stripnl=False)


def _css_class(token: _TokenType) -> str:
    """Pygments' short class for a token, from its nearest ancestor that has one."""
    while token not in STANDARD_TYPES:
        token = token.parent
    return STANDARD_TYPES[token]


def _piece(css: str, text: str) -> str:
    escaped = html.escape(text)
    return f'<span class="{css}">{escaped}</span>' if css else escaped


def _plain_lines(lines: Sequence[str]) -> list[str]:
    return [html.escape(line) for line in lines]


def highlight_lines(lexer: Lexer, lines: Sequence[str]) -> list[str]:
    """The HTML of each line, the lines being read as one piece of code. Falls back to plain
    text if the lexer's lines do not line up with the given ones."""
    if not lines:
        return []
    wanted = len(lines)
    out: list[list[str]] = [[]]
    try:
        for token, value in lexer.get_tokens("\n".join(lines)):
            css = _css_class(token)
            for index, part in enumerate(value.split("\n")):
                if index:
                    out.append([])
                if part:
                    out[-1].append(_piece(css, part))
    except Exception:
        return _plain_lines(lines)
    if len(out) == wanted + 1 and not out[-1]:  # the newline the lexer adds at the end
        out.pop()
    if len(out) != wanted:  # e.g. a lone carriage return, which Pygments reads as a line break
        return _plain_lines(lines)
    return ["".join(line) for line in out]


# ---------------------------------------------------------------- reading the patch


@dataclass
class _Line:
    kind: str
    text: str
    old: int | None
    new: int | None


def _split(patch: str) -> list[str]:
    lines = patch.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _read_hunks(patch: str) -> list[tuple[str, list[_Line]]]:
    hunks: list[tuple[str, list[_Line]]] = []
    old = new = 1
    for line in _split(patch):
        header = _HUNK_HEADER.match(line)
        if header:
            old, new = int(header.group(1)), int(header.group(2))
            hunks.append((line, []))
            continue
        if not hunks:
            if line.startswith(_FILE_HEADER):
                continue
            hunks.append(("", []))  # lines with no hunk header: keep them, counting from 1
        body = hunks[-1][1]
        if line.startswith("\\"):
            body.append(_Line(NOTE, line, None, None))
        elif line.startswith("+"):
            body.append(_Line(ADD, line[1:], None, new))
            new += 1
        elif line.startswith("-"):
            body.append(_Line(DEL, line[1:], old, None))
            old += 1
        else:  # a context line starts with a space; anything else is kept as one
            body.append(_Line(CTX, line[1:] if line.startswith(" ") else line, old, new))
            old += 1
            new += 1
    return hunks


def _colour(lexer: Lexer, side: list[_Line]) -> dict[int, str]:
    """Highlighted HTML of one side of a hunk, by the identity of its lines."""
    done = highlight_lines(lexer, [line.text for line in side])
    return {id(line): code for line, code in zip(side, done, strict=True)}


def _rows(lexer: Lexer, lines: list[_Line], *, highlight: bool) -> tuple[Row, ...]:
    shown = {id(line): html.escape(line.text) for line in lines}
    if highlight:
        # The old side is the context and deleted lines, the new side the context and added
        # ones: each coloured as one piece of code. Context shows the new side's colouring.
        old = _colour(lexer, [x for x in lines if x.kind in (CTX, DEL)])
        new = _colour(lexer, [x for x in lines if x.kind in (CTX, ADD)])
        for line in lines:
            if line.kind == DEL:
                shown[id(line)] = old[id(line)]
            elif line.kind in (CTX, ADD):
                shown[id(line)] = new[id(line)]
    return tuple(Row(x.kind, x.old, x.new, mark_safe(shown[id(x)])) for x in lines)  # noqa: S308


def parse_patch(patch: str, path: str, *, budget: LineBudget | None = None) -> list[Hunk]:
    """The hunks of one file's patch, highlighted for the language `path` names.

    `budget` is shared by the files of a page; without one a fresh budget applies its per-file
    cap. Past the budget a hunk's rows are escaped plain text. Never raises: a line that is not
    part of a unified diff is shown as context."""
    budget = budget if budget is not None else LineBudget()
    budget.start_file()
    lexer = lexer_for(path)
    hunks = []
    for header, lines in _read_hunks(patch or ""):
        size = sum(len(x.text) for x in lines)
        highlight = size <= HUNK_CHARS and budget.take(len(lines))
        hunks.append(Hunk(header, _rows(lexer, lines, highlight=highlight)))
    return hunks


def count_changes(hunks: Iterable[Hunk]) -> tuple[int, int]:
    """(additions, deletions) from the rows of a file's hunks."""
    rows = [row for hunk in hunks for row in hunk.rows]
    return sum(r.kind == ADD for r in rows), sum(r.kind == DEL for r in rows)
