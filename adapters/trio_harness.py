"""Reads what trio-test-harness produces. This module is the only place in the codebase that
knows that harness's file names (collect arrives in milestone 7)."""

from drivers.base import ArtifactSource

from .base import PROVIDES, Result, Run, register_adapter


class TrioHarnessAdapter:
    key = "trio_harness"
    provides = frozenset(PROVIDES)

    def collect(self, source: ArtifactSource, run: Run) -> Result:
        raise NotImplementedError("Arrives in milestone 7.")


register_adapter(TrioHarnessAdapter())
