"""Small words for pages."""

from datetime import datetime

from django.utils.timesince import timesince

from . import clock


def ago(moment: datetime) -> str:
    """ "3 hours ago", "just now": one unit, as people say it."""
    now = clock.now()
    if (now - moment).total_seconds() < 60:
        return "just now"
    return f"{timesince(moment, now, depth=1)} ago".replace("\xa0", " ")


def clock_time(moment: datetime) -> str:
    """ "14:02" (UTC, as every time here is)."""
    return moment.strftime("%H:%M")
