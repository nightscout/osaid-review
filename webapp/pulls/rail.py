"""What the side rail says about the head's failing checks: the step each broke at, and why
(pulls.failures: the errors it left, or else the ones at the end of its log), each error linked
to its line in the job's log (pulls.joblog). Read in the view, so the template only draws; the
reads are few (at most `LIMIT` checks, and `LOG_LIMIT` logs) and every one goes through
`PullData`, which keeps them briefly.
"""

from dataclasses import dataclass

from . import failures, joblog
from .checks import FAILED, RUNNING, SKIPPED, CheckItem, Summary, failed_step
from .failures import Failure
from .joblog import LinkedError
from .prdata import PullData

LIMIT = 5  # failing checks looked into; the others are listed without detail
# Of those, the ones whose log is read: for its errors when it left no annotation worth showing,
# and for the lines its errors are on. The others' errors link to the step that failed.
LOG_LIMIT = 3
SHOWN = 3  # errors listed under a check; the rest are on the Checks tab


@dataclass(frozen=True)
class RailRow:
    item: CheckItem
    word: str  # "Failed at “Run SwiftLint”"; how long it took is item.took
    errors: tuple[LinkedError, ...]  # the first SHOWN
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
    errors: tuple[LinkedError, ...] = ()
    run = item.run
    if item.outcome == FAILED and detailed and run is not None and run.is_actions:
        steps = data.steps(run.id)
        step = failed_step(steps)
        if step is not None:
            word = f"Failed at “{step.name}”"
        notes = (data.annotations(run.id, finished=True) or []) if run.annotation_count else []
        found = failures.from_annotations(notes)
        log = data.job_log(run.id, finished=True) if may_read_log else None
        if not found and log is not None:
            end = joblog.tail(log)
            found = failures.from_log(end.text, end.start)
        where = joblog.Locator(joblog.job_page(data.repo, run), steps, notes, log)
        errors = where.errors(found[:SHOWN])
    return RailRow(item, word, errors, len(found))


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
