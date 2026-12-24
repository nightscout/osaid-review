"""The worker container's one endpoint (osaid_review.urls_worker, `deploy/entrypoint.sh worker`):
a wake-up message's trigger calls it, and it runs what waits until nothing does. The container is
private, so the platform checks who calls. Off until TASKS_WAKE_QUEUE_URL is set on the web
container, which until then starts its own processes.
"""

import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

from django.conf import settings
from django.db import connections
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import runner, wake

logger = logging.getLogger(__name__)

LOOK_SECONDS = 5  # how soon a row asked for meanwhile gets a free place

_one_at_a_time = threading.Lock()


def _run(task_type: runner.TaskType, row_id: int) -> None:
    try:
        task_type.run(row_id)
    except Exception as error:
        logger.exception("%s %s crashed: %s", task_type.kind, row_id, type(error).__name__)
    finally:
        connections.close_all()  # this thread's connection back to the pool


def _seconds_to_start_in() -> float:
    """How far into a request a session may still start and end within it."""
    longest = max(runner.get(kind).stale_after.total_seconds() for kind in runner.kinds())
    return max(0.0, settings.TASK_TIMEOUT_SECONDS - longest)


def drain() -> int:
    """Run what waits. Returns how many sessions ran."""
    until = time.monotonic() + _seconds_to_start_in()
    ran, running, first = 0, set[Future](), True
    with ThreadPoolExecutor(settings.TASKS_AT_ONCE, thread_name_prefix="task") as pool:
        while True:
            if first or time.monotonic() < until:
                runner.settle_all()
                for task_type, row in runner.reserve():
                    running.add(pool.submit(_run, task_type, row.pk))
                    ran += 1
            first = False
            if not running:
                break
            _, running = wait(running, timeout=LOOK_SECONDS, return_when=FIRST_COMPLETED)
    if runner.any_waiting():
        wake.again()
    return ran


@csrf_exempt
@require_POST
def run(request: HttpRequest) -> HttpResponse:
    # A second message waits rather than being refused: the trigger gives up after three tries
    with _one_at_a_time:
        ran = drain()
    logger.info("woken: %d sessions run", ran)
    return HttpResponse(status=204)
