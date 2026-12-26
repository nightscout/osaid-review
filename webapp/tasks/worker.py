"""The worker container's one endpoint (osaid_review.urls_worker, `deploy/entrypoint.sh worker`). A
wake-up message's trigger calls it, and the platform starts a container for it when the others are
busy. It runs what waits, one after another, until nothing does. The container is private, so the
platform checks who calls.
"""

import logging
import time

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import runner, wake

logger = logging.getLogger(__name__)


def _seconds_to_start_in() -> float:
    """How far into a request a session may still start and end within it."""
    longest = max(runner.get(kind).stale_after.total_seconds() for kind in runner.kinds())
    return settings.TASK_TIMEOUT_SECONDS - longest


def drain() -> int:
    """Run what waits. Returns how many sessions ran."""
    until = time.monotonic() + _seconds_to_start_in()
    ran = 0
    while True:
        runner.settle_all()
        taken = runner.take(1)
        if not taken:
            return ran
        for task_type, row in taken:
            try:
                task_type.run(row.pk)
            except Exception as error:
                logger.exception("%s %s crashed: %s", task_type.kind, row.pk, type(error).__name__)
        ran += 1
        if time.monotonic() >= until:
            if runner.any_waiting():
                wake.send()  # for a request with its whole time ahead of it
            return ran


@csrf_exempt
@require_POST
def run(request: HttpRequest) -> HttpResponse:
    ran = drain()
    logger.info("woken: %d sessions run", ran)
    return HttpResponse(status=204)
