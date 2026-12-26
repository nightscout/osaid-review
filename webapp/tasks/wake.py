"""The message that wakes the worker container (tasks.worker): a Scaleway Queue whose trigger calls
it. The message says nothing, because the rows are the queue: one that is lost or comes twice costs
a delay or an empty look. Nothing is sent unless TASKS_WAKE_QUEUE_URL is set.
"""

import logging
from functools import cache

from django.conf import settings
from django.core.cache import cache as shared

logger = logging.getLogger(__name__)

AGAIN_SECONDS = 60


@cache
def _sqs():
    import boto3

    return boto3.client(
        "sqs",
        endpoint_url=settings.TASKS_WAKE_SQS_ENDPOINT_URL,
        region_name=settings.TASKS_WAKE_REGION,
        aws_access_key_id=settings.TASKS_WAKE_ACCESS_KEY_ID,
        aws_secret_access_key=settings.TASKS_WAKE_SECRET_ACCESS_KEY,
    )


def send() -> None:
    """A failure is logged and no more: the next sweep sends another (tasks.runner)."""
    if not settings.TASKS_WAKE_QUEUE_URL:
        return
    try:
        _sqs().send_message(QueueUrl=settings.TASKS_WAKE_QUEUE_URL, MessageBody="wake")
    except Exception as error:
        logger.warning("the worker's wake-up was not sent: %s", type(error).__name__)


def again() -> None:
    """For a row that still waits: at most once a minute, as its first message may be on its way."""
    if shared.add("tasks:woken", 1, AGAIN_SECONDS):
        send()
