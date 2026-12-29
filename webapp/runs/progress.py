"""What the run page says while a run is going: the steps, how long it has waited or run, and
when it was last checked. One builder feeds both the page and `status.json`, so the page that
updates itself says exactly what a fresh load would.

Everything here is chosen from the run's snapshot (its capabilities), never from what strategy
or driver it is.
"""

from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from registry.describe import minutes_words

from .models import COMPLETED, IN_PROGRESS, QUEUED, STARTING, TestRun
from .sync import check_failed

WAITING = "Waiting for a free machine"
NO_STEPS = "This strategy does not report individual steps."
STARTING_TEXT = "The request is being sent."
COULD_NOT_CHECK = "Could not check just now."
OVERDUE = (
    "GitHub has not shown this run yet. It may not have started; check the strategy's Actions page."
)
UPDATES_ITSELF = "This page updates itself; you can close it."

_MARKS = {"success": "✓", "failure": "✗", "cancelled": "⊘"}


def _clock(seconds: float | int | None) -> str:
    if seconds is None:
        return ""
    total = max(0, int(seconds))
    return f"{total // 60}:{total % 60:02d}"


def _duration(seconds: float | int) -> str:
    """A wait or a run time in words: "under a minute", "4 minutes", "1 hour 5 minutes"."""
    minutes = max(0, int(seconds)) // 60
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    hours, rest = divmod(minutes, 60)
    text = f"{hours} hour{'' if hours == 1 else 's'}"
    return f"{text} {rest} minute{'' if rest == 1 else 's'}" if rest else text


def step_rows(run: TestRun) -> list[dict[str, str]]:
    """The run's steps for display: a mark, the name, and the time (or how it ended)."""
    rows = []
    for step in run.steps or ():
        state = str(step.get("state", ""))
        conclusion = str(step.get("conclusion") or "")
        if state == "in_progress":
            mark = "▸"
            elapsed = None
            # Only the step's own start: counted from the run's, a wait would land on the step
            began = parse_datetime(str(step.get("started_at") or ""))
            if began is not None and run.state == IN_PROGRESS:
                elapsed = max(0, (timezone.now() - began).total_seconds())
            note = _clock(elapsed)
        elif state == "completed":
            mark = _MARKS.get(conclusion, "·") if conclusion != "skipped" else "·"
            note = {"skipped": "skipped", "cancelled": "cancelled"}.get(
                conclusion, _clock(step.get("seconds"))
            )
        else:
            mark, note = "·", ""
        rows.append(
            {
                "name": str(step.get("name", "")),
                "state": state,
                "conclusion": conclusion,
                "mark": mark,
                "time": note,
            }
        )
    return rows


def status_line(run: TestRun) -> str:
    """The one sentence of where a run is, for the part of the page that has no step list."""
    now = timezone.now()
    if run.state == STARTING:
        return STARTING_TEXT
    if run.state == QUEUED:
        return f"{WAITING} · {_duration((now - run.created_at).total_seconds())}"
    if run.state == IN_PROGRESS:
        least, most = run.snapshot.get("typical_minutes", (0, 0)) or (0, 0)
        usual = f" · usually {minutes_words(least, most)}" if most else ""
        if run.started_at is None:  # not the time since it was asked for: that has the wait in it
            return f"Running{usual}"
        return f"Running {_duration((now - run.started_at).total_seconds())}{usual}"
    return ""


def stopped_text(run: TestRun) -> str:
    """What stopped a run that ended without finishing, in plain words."""
    if run.conclusion == "cancelled":
        who = f" by {run.cancelled_by_login}" if run.cancelled_by_login else ""
        return f"Cancelled{who}. What it had done was discarded, so there is no result."
    if run.conclusion == "timed_out":
        step = run.failed_step
        return (
            f'The run timed out at the step "{step}". There is no verdict.'
            if step
            else "The run timed out. There is no verdict."
        )
    step = run.failed_step
    return (
        f'The run failed at the step "{step}". There is no verdict.'
        if step
        else "The run failed. There is no verdict."
    )


def checked_seconds(run: TestRun) -> int | None:
    if run.synced_at is None:
        return None
    return max(0, int((timezone.now() - run.synced_at).total_seconds()))


def checked_line(run: TestRun) -> str:
    seconds = checked_seconds(run)
    if seconds is None:
        return "Not checked yet."
    unit = "second" if seconds == 1 else "seconds"
    if seconds >= 120:
        return f"Checked {seconds // 60} minutes ago."
    return f"Checked {seconds} {unit} ago."


def for_page(run: TestRun) -> dict[str, Any]:
    """Everything the progress region draws, and the steps card of a run that has ended."""
    steps = "steps" in run.capabilities
    rows = step_rows(run) if steps and run.state != QUEUED else []
    return {
        "active": run.is_active,
        "has_steps": steps,
        # while it waits for a machine the list is replaced by how long it has waited; once it
        # has ended the page lists the steps in the side rail instead
        "steps": rows,
        "passed": sum(1 for row in rows if row["conclusion"] == "success"),
        "skipped": sum(1 for row in rows if row["conclusion"] == "skipped"),
        "line": status_line(run),
        "queued": run.state == QUEUED,
        "no_steps_note": NO_STEPS if not steps and run.state == IN_PROGRESS else "",
        "checked": checked_line(run),
        "checked_seconds": checked_seconds(run),
        "could_not_check": check_failed(run),
        "overdue": run.match_overdue,
        "overdue_text": OVERDUE,
        "updates_itself": UPDATES_ITSELF,
    }


def for_json(run: TestRun) -> dict[str, Any]:
    info = for_page(run)
    return {
        "id": run.pk,
        "state": run.state,
        "state_label": run.state_label,
        "conclusion": run.conclusion,
        "active": run.is_active,
        "done": not run.is_active,
        "completed": run.state == COMPLETED,
        "steps": info["steps"],
        "has_steps": info["has_steps"],
        "line": info["line"],
        "no_steps_note": info["no_steps_note"],
        "checked_seconds_ago": checked_seconds(run),
        "checked": info["checked"],
        "could_not_check": info["could_not_check"],
        "could_not_check_text": COULD_NOT_CHECK,
        "overdue": info["overdue"],
    }
