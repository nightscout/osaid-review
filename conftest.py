"""Fixtures for every test."""

from contextlib import ExitStack

import pytest


@pytest.fixture
def use_registry():
    """Swap in another registry for the test: `use_registry(toml_text)`, or a path, or a
    Registry. Whatever was loaded before comes back afterwards."""
    from registry.testing import use_registry as swap

    with ExitStack() as stack:
        yield lambda source: stack.enter_context(swap(source))


@pytest.fixture(autouse=True)
def _clean_github_state():
    """No simulated outage, and no overridden gateway, carries over from one test to the next."""
    from django.core.cache import cache

    from github import apps, set_gateway

    cache.clear()
    apps.reset()
    yield
    cache.clear()
    apps.reset()
    set_gateway(None)


@pytest.fixture
def use_gateway():
    """Swap in another GitHub gateway for the test: `use_gateway(gateway)`. Whatever was in
    place comes back afterwards."""
    from github.testing import use_gateway as swap

    with ExitStack() as stack:
        yield lambda gateway: stack.enter_context(swap(gateway))
