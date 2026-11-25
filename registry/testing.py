"""Helpers for tests that need a registry other than the shipped one."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .loader import load_path, load_text
from .model import Registry
from .store import set_registry

# The connection section most test configs need
CONNECTIONS = """
[connections.main]
default = true
"""


@contextmanager
def use_registry(source: str | Path | Registry) -> Iterator[Registry]:
    """Make `source` the registry for the duration: TOML text, a path to a file, or a Registry."""
    if isinstance(source, Registry):
        registry = source
    elif isinstance(source, Path):
        registry = load_path(source)
    else:
        registry = load_text(source, "test projects.toml")
    previous = set_registry(registry)
    try:
        yield registry
    finally:
        set_registry(previous)
