"""The loaded registry, kept for the life of the process."""

from pathlib import Path

from django.conf import settings

from .loader import load_path
from .model import Registry

_current: Registry | None = None


def config_path() -> Path:
    return Path(settings.PROJECTS_CONFIG)


def get_registry() -> Registry:
    """The registry loaded from settings.PROJECTS_CONFIG, loaded on first use."""
    global _current
    if _current is None:
        _current = load_path(config_path())
    return _current


def set_registry(registry: Registry | None) -> Registry | None:
    """Swap the registry (None: forget it, so the next get_registry loads the file again).
    Returns the one it replaced. For tests."""
    global _current
    previous, _current = _current, registry
    return previous
