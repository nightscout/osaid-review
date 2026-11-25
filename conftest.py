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
