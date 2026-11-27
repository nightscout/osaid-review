"""Helpers for tests that need a gateway other than the configured one."""

from collections.abc import Iterator
from contextlib import contextmanager

from . import set_gateway
from .gateway import Gateway


@contextmanager
def use_gateway(gateway: Gateway) -> Iterator[Gateway]:
    """Make `gateway` the one `get_gateway()` returns for the duration."""
    previous = set_gateway(gateway)
    try:
        yield gateway
    finally:
        set_gateway(previous)
