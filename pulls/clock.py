"""The clock the caches go by, in one place so a test can move it."""

from datetime import datetime

from django.utils import timezone


def now() -> datetime:
    return timezone.now()
