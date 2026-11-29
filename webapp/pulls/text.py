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


def seconds_ago(moment: datetime) -> str:
    """ "20 seconds ago" to the second under a minute ("just now" under one), else as ago()."""
    seconds = int((clock.now() - moment).total_seconds())
    if seconds < 1:
        return "just now"
    if seconds < 60:
        return f"{seconds} second{'' if seconds == 1 else 's'} ago"
    return ago(moment)


def clock_time(moment: datetime) -> str:
    """ "14:02" (UTC, as every time here is)."""
    return moment.strftime("%H:%M")
