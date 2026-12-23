"""What the side rail says about the head's failing checks: the step each broke at, and why
(pulls.failures: the errors it left, or else the ones at the end of its log), each error linked
to its line in the job's log (pulls.joblog). Read in the view, so the template only draws; the
reads are few (at most `LIMIT` checks, and `LOG_LIMIT` logs) and every one goes through
`PullData`, which keeps them briefly.

Those reads are not saved with the page's own, so the first look at a failing check waits for
GitHub (a few seconds for a pull request with several). Where the page may leave them for later
(`PullData.defers`), it is drawn with the ones already kept and the others `pending`: the rail
lists those checks with a line saying their details are loading, and the browser fetches the
checks box again whole from pulls.pr_views.rail_checks, which reads them.
"""

from dataclasses import dataclass

from osaid_review import timing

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
    pending: bool = False  # its details are not read yet: the browser fetches them

    @property
    def more(self) -> int:
        return self.found - len(self.errors)


@dataclass(frozen=True)
class Rail:
    attention: tuple[RailRow, ...]  # failed, then running
    passed: tuple[CheckItem, ...]  # passed, then skipped: the folded list

    @property
    def pending(self) -> bool:
        return any(row.pending for row in self.attention)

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
        steps = data.steps(run.id, finished=True)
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


def _row_or_pending(
    data: PullData, item: CheckItem, detailed: bool, may_read_log: bool, defer: bool
) -> RailRow:
    if not defer:
        return _row(data, item, detailed, may_read_log)
    before = data.deferred
    with data.cached_only():
        row = _row(data, item, detailed, may_read_log)
    if data.deferred > before:
        return RailRow(item, item.word, (), 0, pending=True)
    return row


@timing.timed("pull_rail")
def build(data: PullData, summary: Summary | None, *, defer: bool = False) -> Rail | None:
    """None when the head's checks could not be read. With `defer`, a failing check whose details
    GitHub has not been asked for lately is `pending` instead of read."""
    if summary is None:
        return None
    attention, detailed = [], 0
    for item in summary.items:
        if item.outcome not in (FAILED, RUNNING):
            continue
        with_detail = item.outcome == FAILED and detailed < LIMIT
        detailed += item.outcome == FAILED
        attention.append(
            _row_or_pending(data, item, with_detail, detailed <= LOG_LIMIT, defer and with_detail)
        )
    passed = tuple(item for item in summary.items if item.outcome not in (FAILED, RUNNING))
    return Rail(tuple(attention), passed)
