"""What the side rail says about the head's failing checks: the step each broke at, and why
(pulls.failures: the errors it left, or else the ones at the end of its log). Read in the view, so
the template only draws; the reads are few (at most `LIMIT` checks, and `LOG_LIMIT` logs) and
every one goes through `PullData`, which keeps them briefly.
"""

from dataclasses import dataclass

from . import failures
from .checks import FAILED, RUNNING, SKIPPED, CheckItem, Summary, failed_step
from .failures import Failure
from .prdata import PullData

LIMIT = 5  # failing checks looked into; the others are listed without detail
LOG_LIMIT = 3  # of those, the ones whose log is read when they left no errors worth showing
SHOWN = 3  # errors listed under a check; the rest are on the Checks tab


@dataclass(frozen=True)
class RailRow:
    item: CheckItem
    word: str  # "Failed at “Run SwiftLint”"; how long it took is item.took
    errors: tuple[Failure, ...]  # the first SHOWN
    found: int  # errors found in all

    @property
    def more(self) -> int:
        return self.found - len(self.errors)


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


def _row(data: PullData, item: CheckItem, detailed: bool, may_read_log: bool) -> RailRow:
    word = item.word
    found: tuple[Failure, ...] = ()
    run = item.run
    if item.outcome == FAILED and detailed and run is not None and run.is_actions:
        step = failed_step(data.steps(run.id))
        if step is not None:
            word = f"Failed at “{step.name}”"
        if run.annotation_count:
            found = failures.from_annotations(data.annotations(run.id, finished=True) or [])
        if not found and may_read_log:
            found = failures.from_log(data.log_tail(run.id, finished=True) or "")
    return RailRow(item, word, found[:SHOWN], len(found))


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
        attention.append(_row(data, item, with_detail, may_read_log=detailed <= LOG_LIMIT))
    passed = tuple(item for item in summary.items if item.outcome not in (FAILED, RUNNING))
    return Rail(tuple(attention), passed)
