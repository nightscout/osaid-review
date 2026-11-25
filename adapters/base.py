"""What a result adapter is, and the table of the adapters that exist.

An adapter turns what a finished run left behind into the one normalized result every
strategy shares. Strategies name an adapter by key.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from drivers.base import ArtifactSource

PROVIDES = frozenset({"verdict", "summary", "report", "comment", "tested"})
VERDICTS = ("works", "broken", "inconclusive")

Run = Any


@dataclass(frozen=True)
class Result:
    verdict: str | None = None  # one of VERDICTS, or None for no verdict
    summary: str = ""
    report: bytes | None = None  # HTML, untrusted
    comment: str | None = None
    tested: list[Mapping[str, str]] = field(default_factory=list)  # {"repo": ..., "sha": ...}


class ResultAdapter(Protocol):
    key: str
    provides: frozenset[str]  # a subset of PROVIDES

    def collect(self, source: ArtifactSource, run: Run) -> Result: ...


_ADAPTERS: dict[str, ResultAdapter] = {}


def register_adapter(adapter: ResultAdapter, *, replace: bool = False) -> ResultAdapter:
    if not adapter.key or not set(adapter.provides) <= PROVIDES:
        raise ValueError(f"Adapter {adapter.key!r} has an empty key or an unknown output.")
    if adapter.key in _ADAPTERS and not replace:
        raise ValueError(f"An adapter is already registered for {adapter.key!r}.")
    _ADAPTERS[adapter.key] = adapter
    return adapter


def get_adapter(key: str) -> ResultAdapter:
    return _ADAPTERS[key]


def adapter_keys() -> list[str]:
    return sorted(_ADAPTERS)
