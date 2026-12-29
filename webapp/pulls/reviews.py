"""What the Reviews cell of a list row and the Reviews card of a pull request page say: GitHub's
review decision, then the people other than the author who reviewed or commented, each marked by
where their reviews leave them (approved, asked for changes, or commented)."""

from collections.abc import Iterable
from dataclasses import dataclass

from github.gateway import Timeline
from github.people import participants

from .models import PullRequest

# What a review decision is called, and the suffix of the `rv-` class that colours it
DECISIONS = {
    "approved": ("Approved", "approved"),
    "changes_requested": ("Changes requested", "changes"),
    "review_required": ("Review required", "requested"),
}
NO_REVIEW = ("No review", "none")
# Where a person's reviews leave them (github.STANCES), in words for a screen reader, and the
# suffix of the `who-` class that draws its mark
STANCE_WORDS = {
    "approved": ("approved", "approved"),
    "changes_requested": ("asked for changes", "changes"),
    "commented": ("commented", "commented"),
}
# How many a list row names of each kind (assignees, reviewers, commenters); the rest are counted
ROW_PEOPLE = 3


@dataclass(frozen=True)
class Person:
    login: str
    word: str  # "approved", "asked for changes", "commented"
    css: str  # the `who-` class suffix


@dataclass(frozen=True)
class Group:
    """People named together, and those counted after them as "+N more"."""

    people: tuple[Person, ...]
    hidden: tuple[str, ...] = ()  # the logins not named

    @property
    def more(self) -> int:
        return len(self.hidden)


@dataclass(frozen=True)
class Reviews:
    decision: str  # "Approved"
    css: str  # its `rv-` class suffix
    groups: tuple[Group, ...]

    @property
    def people(self) -> tuple[Person, ...]:
        """Those named."""
        return tuple(person for group in self.groups for person in group.people)


def _people(found: Iterable[tuple[object, object]]) -> tuple[Person, ...]:
    return tuple(
        Person(login, *STANCE_WORDS[stance])
        for login, stance in found
        if isinstance(login, str) and login and stance in STANCE_WORDS
    )


def _saved(pr: PullRequest) -> list[tuple[object, object]]:
    """The (login, stance) pairs saved with the row facts."""
    entries = pr.people if isinstance(pr.people, list) else []
    return [(e[0], e[1]) for e in entries if isinstance(e, list) and len(e) == 2]


def _capped(people: list[Person]) -> Group:
    return Group(tuple(people[:ROW_PEOPLE]), tuple(p.login for p in people[ROW_PEOPLE:]))


def for_row(pr: PullRequest) -> Reviews | None:
    """A list row's: from the row facts, None when they are about an older head commit (as for
    everything else they say). Reviewers (those who asked for changes, then those who approved)
    and then commenters, each named up to ROW_PEOPLE."""
    if not pr.facts_current:
        return None
    people = _people(_saved(pr))
    words, css = DECISIONS.get(pr.review_decision, NO_REVIEW)
    reviewers = sorted(
        (p for p in people if p.css != "commented"), key=lambda p: p.css != "changes"
    )
    commenters = [p for p in people if p.css == "commented"]
    return Reviews(words, css, (_capped(reviewers), _capped(commenters)))


def for_page(pr: PullRequest, timeline: Timeline | None) -> Reviews:
    """A pull request page's: everyone, from the conversation the page has just read (the row
    facts' list when it could not be read). The decision is GitHub's, from the row facts; when
    those are about an older head commit, it is worked out from the reviews."""
    if timeline is not None:
        found = [(p.login, p.stance) for p in participants(timeline.events, pr.author_login)]
    else:
        found = _saved(pr)
    if pr.facts_current:
        decision = pr.review_decision
    else:
        stances = {stance for _, stance in found}
        decision = next((s for s in ("changes_requested", "approved") if s in stances), "")
    words, css = DECISIONS.get(decision, NO_REVIEW)
    return Reviews(words, css, (Group(_people(found)),))
