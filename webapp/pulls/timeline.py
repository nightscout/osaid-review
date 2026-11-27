"""The Overview's conversation: what GitHub says happened on a pull request, with this app's
agentic tests among it, as plain objects a template only has to draw.

Everything is worked out here (grouping commits into pushes, cleaning bodies, picking the words),
so the view has read all it needs before the page is drawn and the heading's notice that GitHub
could not be reached is right. Every body that comes from GitHub goes through `clean_html`; all
other text (logins, commit messages) is left for the template to escape.
"""

import html
import re
from dataclasses import dataclass
from datetime import datetime

from django.utils.safestring import SafeString

from github.gateway import (
    CLOSED,
    COMMENT,
    COMMITTED,
    FORCE_PUSH,
    MERGED,
    READY,
    REOPENED,
    REVIEW,
    TO_DRAFT,
    Timeline,
    TimelineEvent,
)
from runs.models import ACTIVE_STATES, START_FAILED, TestRun

from .checks import GLYPH, WORDS, Summary, safe_link
from .models import PullRequest
from .render.sanitize import clean_html

FOLD_AFTER = 30  # more entries than this: the earliest sit behind "Show N earlier"
SUMMARY_LENGTH = 140

# The rollup a commit event carries, as the glyph and word the pages use for CI
_ROLLUP = {
    "success": ("success", WORDS["success"]),
    "failure": (GLYPH["failure"], WORDS["failure"]),
    "pending": (GLYPH["running"], WORDS["running"]),
}

# What each review says, the mark in the timeline's margin, and the class that colours it
_REVIEWS = {
    "approved": ("approved", "✓", "tl-approved"),
    "changes_requested": ("requested changes", "±", "tl-changes"),
    "commented": ("commented", "…", ""),
    "dismissed": ("had a review dismissed", "\u00d7", ""),
}
_STATES = {
    MERGED: ("merged this", "⇢"),
    CLOSED: ("closed this", "\u00d7"),
    REOPENED: ("reopened this", "↺"),
    READY: ("marked this ready for review", "●"),
    TO_DRAFT: ("converted this to a draft", "○"),
}

_BLOCK_END = re.compile(
    r"</(?:p|div|li|h[1-6]|pre|blockquote|tr|summary)>|<br\s*/?>", re.IGNORECASE
)
_TAGS = re.compile(r"<[^>]*>")


def short(sha: str) -> str:
    return sha[:7]


def first_line(cleaned_html: str) -> str:
    """The first line of text of some (already cleaned) HTML, for a folded entry's summary."""
    text = html.unescape(_TAGS.sub("", _BLOCK_END.sub("\n", cleaned_html)))
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line if len(line) <= SUMMARY_LENGTH else line[: SUMMARY_LENGTH - 1].rstrip() + "…"


def title_of(message: str) -> str:
    """A commit message's first line."""
    return message.strip().split("\n", 1)[0]


@dataclass(frozen=True)
class PushedCommit:
    sha: str
    title: str
    url: str  # this app's page of the commit


@dataclass(frozen=True)
class Push:
    """One or more commits by the same person, in a row."""

    at: datetime
    actor: str
    commits: tuple[PushedCommit, ...]
    is_head: bool
    # The last commit's checks: the full summary for the head, else GitHub's rollup
    summary: Summary | None
    glyph: str
    word: str
    checks_url: str
    kind: str = "push"
    mark: str = "↑"

    @property
    def count(self) -> int:
        return len(self.commits)


@dataclass(frozen=True)
class ForcePush:
    at: datetime
    actor: str
    before: str
    after: str
    kind: str = "force"
    mark: str = "↑"


@dataclass(frozen=True)
class Review:
    at: datetime
    actor: str
    verb: str
    mark: str
    tone: str  # the stylesheet class that colours the mark, or ""
    body: SafeString
    comments: int  # comments on the code it carried
    url: str
    kind: str = "review"


@dataclass(frozen=True)
class Comment:
    at: datetime
    actor: str
    body: SafeString
    url: str
    is_bot: bool
    summary: str  # a bot comment's first line
    kind: str = "comment"


@dataclass(frozen=True)
class State:
    """Merged, closed, reopened, ready for review, converted to a draft."""

    at: datetime
    actor: str
    verb: str
    mark: str
    kind: str = "state"


@dataclass(frozen=True)
class RunEntry:
    at: datetime
    run: TestRun
    verb: str
    kind: str = "run"
    mark: str = "◆"


Item = Push | ForcePush | Review | Comment | State | RunEntry


@dataclass(frozen=True)
class Conversation:
    folded: tuple[Item, ...]  # the earliest entries, behind "Show N earlier"
    shown: tuple[Item, ...]
    complete: bool  # False: GitHub has older entries than were read
    read: bool  # False: the conversation could not be read at all

    @property
    def count(self) -> int:
        return len(self.folded) + len(self.shown)


def _push(events: list[TimelineEvent], pr: PullRequest, head: Summary | None, who: str) -> Push:
    last = events[-1]
    is_head = any(event.sha == pr.head_sha for event in events)
    glyph, word = "", ""
    summary = None
    if is_head and head is not None and head.items:
        summary = head
        glyph, word = head.state, head.label
    elif last.checks in _ROLLUP:
        glyph, word = _ROLLUP[last.checks]
    return Push(
        at=last.at,
        actor=who,
        commits=tuple(
            PushedCommit(event.sha, title_of(event.message), f"{pr.path}commits/{event.sha}/")
            for event in events
        ),
        is_head=is_head,
        summary=summary,
        glyph=glyph,
        word=word,
        checks_url=f"{pr.path}checks/?sha={last.sha}",
    )


def _actor_of(event: TimelineEvent) -> str:
    return event.actor or event.author_name


def _item(event: TimelineEvent) -> Item | None:
    if event.kind == FORCE_PUSH:
        return ForcePush(event.at, event.actor, short(event.before_sha), short(event.sha))
    if event.kind == REVIEW:
        verb, mark, tone = _REVIEWS.get(event.review_state, _REVIEWS["commented"])
        return Review(
            event.at,
            event.actor,
            verb,
            mark,
            tone,
            clean_html(event.body_html),
            event.review_comments,
            safe_link(event.html_url),
        )
    if event.kind == COMMENT:
        body = clean_html(event.body_html)
        return Comment(
            event.at,
            event.actor,
            body,
            safe_link(event.html_url),
            event.actor_is_bot,
            first_line(body) if event.actor_is_bot else "",
        )
    if event.kind in _STATES:
        verb, mark = _STATES[event.kind]
        return State(event.at, event.actor, verb, mark)
    return None


def github_items(timeline: Timeline | None, pr: PullRequest, head: Summary | None) -> list[Item]:
    """The events as entries: commits in a row by one person become a push, each push says how
    its last commit's checks went. Oldest first."""
    items: list[Item] = []
    row: list[TimelineEvent] = []

    def close_row() -> None:
        if row:
            items.append(_push(row, pr, head, _actor_of(row[0])))
            row.clear()

    for event in timeline.events if timeline else ():
        if event.kind == COMMITTED:
            if row and _actor_of(row[0]) != _actor_of(event):
                close_row()
            row.append(event)
            continue
        close_row()
        item = _item(event)
        if item is not None:
            items.append(item)
    close_row()
    return items


def run_items(runs: list[TestRun]) -> list[Item]:
    items: list[Item] = []
    for run in runs:
        if run.state in ACTIVE_STATES:
            verb = "started"
        elif run.state == START_FAILED:
            verb = "tried to start"
        else:
            verb = "ran"
        items.append(RunEntry(run.created_at, run, verb))
    return items


def build(
    timeline: Timeline | None,
    pr: PullRequest,
    runs: list[TestRun],
    head: Summary | None,
    *,
    fold_after: int = FOLD_AFTER,
) -> Conversation:
    """The conversation, oldest first, agentic tests merged in by time. More than `fold_after`
    entries: the earliest ones are set apart."""
    items = github_items(timeline, pr, head) + run_items(runs)
    items.sort(key=lambda item: item.at)  # stable: GitHub's order holds for equal times
    folded = max(0, len(items) - fold_after)
    return Conversation(
        folded=tuple(items[:folded]),
        shown=tuple(items[folded:]),
        complete=timeline.complete if timeline else True,
        read=timeline is not None,
    )
