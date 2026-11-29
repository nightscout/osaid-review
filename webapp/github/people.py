"""Who took part in a pull request's conversation, from its timeline: what RowFacts.people says,
worked out from the entries themselves (the invented data, and the pull request page, which has
read the conversation anyway)."""

from collections.abc import Iterable
from datetime import datetime

from .gateway import COMMENT, REVIEW, Participant, TimelineEvent


def participants(events: Iterable[TimelineEvent], author: str) -> tuple[Participant, ...]:
    """People other than `author` who reviewed or commented: those whose latest review approved
    or asked for changes first (a dismissed review takes that back), then the others, each in the
    order they first took part. Bots are left out."""
    author = author.lower()
    stance: dict[str, str] = {}
    first: dict[str, datetime] = {}
    for event in sorted(events, key=lambda e: e.at):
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
