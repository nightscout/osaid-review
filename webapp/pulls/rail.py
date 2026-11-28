"""What the side rail says about the head's failing checks: the step each broke at, and the
annotations it left. Read in the view, so the template only draws; the reads are few (at most
`LIMIT` checks) and every one goes through `PullData`, which keeps them briefly.
"""

from dataclasses import dataclass

from github.gateway import Annotation

from .checks import FAILED, RUNNING, SKIPPED, CheckItem, Summary, failed_step
from .prdata import PullData

LIMIT = 5  # failing checks looked into; the others are listed without detail


@dataclass(frozen=True)
class RailRow:
    item: CheckItem
    meta: str  # "Failed at “Run SwiftLint”, 1m 12s"
    errors: tuple[Annotation, ...]


@dataclass(frozen=True)
class Rail:
    attention: tuple[RailRow, ...]  # failed, then running
    passed: tuple[CheckItem, ...]  # passed, then skipped: the folded list

    @property
    def skipped_count(self) -> int:
        return sum(1 for item in self.passed if item.outcome == SKIPPED)

    @property
    def passed_count(self) -> int:
        return len(self.passed) - self.skipped_count


def _row(data: PullData, item: CheckItem, detailed: bool) -> RailRow:
    word = item.word
    errors: tuple[Annotation, ...] = ()
    if item.outcome == FAILED and detailed and item.run is not None and item.run.is_actions:
        step = failed_step(data.steps(item.run.id))
        if step is not None:
            word = f"Failed at “{step.name}”"
        if item.run.annotation_count:
            found = data.annotations(item.run.id, finished=True) or []
            errors = tuple(a for a in found if a.level == "failure")
    return RailRow(item, ", ".join(part for part in (word, item.took) if part), errors)


def build(data: PullData, summary: Summary | None) -> Rail | None:
    """None when the head's checks could not be read."""
    if summary is None:
        return None
    attention, detailed = [], 0
    for item in summary.items:
        if item.outcome not in (FAILED, RUNNING):
            continue
        with_detail = item.outcome == FAILED and detailed < LIMIT
        detailed += item.outcome == FAILED
        attention.append(_row(data, item, with_detail))
    passed = tuple(item for item in summary.items if item.outcome not in (FAILED, RUNNING))
    return Rail(tuple(attention), passed)
