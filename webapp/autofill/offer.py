"""Where Autofill is offered, and why a request for one is refused.

An entry of the test picker gets an Autofill button when its strategy has an `autofill` block,
this server has a backend (backends.active), and the person can start the test: their access
lets them, and a runner that starts something is open to them on this pull request. The POST
checks the same again, then the person's daily limit.
"""

from django.http import HttpRequest

from accounts.access import project_decisions
from pulls.picker import Entry, build
from pulls.text import clock_time
from registry import get_registry

from . import backends, runner

CLOSED = "This pull request is closed."
OFF = "Autofill is not available on this server."
UNKNOWN = "That test does not exist for this pull request."
NOT_SET_UP = "This test has no autofill."
CANNOT_START = "Autofill is for people who can start this test."


def _set_up(entry: Entry) -> bool:
    strategy = get_registry().project(entry.project_key).strategy(entry.strategy_key)
    return strategy.autofill is not None


def _can_start(entry: Entry) -> bool:
    return entry.can_start and any(r.usable and r.starts for r in entry.runners)


def offered(entry: Entry) -> bool:
    """Whether the entry gets an Autofill button (the person's daily limit aside)."""
    return entry.is_option and bool(backends.active()) and _set_up(entry) and _can_start(entry)


def entry_for(
    request: HttpRequest, resolution, project_key: str, strategy_key: str
) -> Entry | None:
    picker = build(
        get_registry(),
        resolution,
        project_decisions(request),
        request.user.get_username(),
        project_key or None,
    )
    value = f"{project_key}/{strategy_key}"
    return next((e for e in picker.entries if e.is_option and e.value == value), None)


def refusal(request: HttpRequest, pr, resolution, project_key: str, strategy_key: str) -> str:
    """Why this person may not autofill this test of this pull request, "" when they may."""
    if not pr.is_open:
        return CLOSED
    if not backends.active():
        return OFF
    entry = entry_for(request, resolution, project_key, strategy_key)
    if entry is None:
        return UNKNOWN
    if not _set_up(entry):
        return NOT_SET_UP
    if not _can_start(entry):
        return CANNOT_START
    return ""


def used_up(user) -> str:
    """The sentence for a person who has reached the daily limit, "" for one who has not."""
    when = runner.next_available(user)
    if when is None:
        return ""
    return (
        f"You have used your {runner.DAILY_LIMIT} autofills for today. "
        f"The next is available at {clock_time(when)}."
    )
