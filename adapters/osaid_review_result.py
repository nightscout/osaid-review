"""The documented contract for new strategies: an artifact named `osaid-review-result` holding
a `result.json` (collect arrives in milestone 7)."""

from drivers.base import ArtifactSource

from .base import PROVIDES, Result, Run, register_adapter


class OsaidReviewResultAdapter:
    key = "osaid_review_result"
    provides = frozenset(PROVIDES)

    def collect(self, source: ArtifactSource, run: Run) -> Result:
        raise NotImplementedError("Arrives in milestone 7.")


register_adapter(OsaidReviewResultAdapter())
