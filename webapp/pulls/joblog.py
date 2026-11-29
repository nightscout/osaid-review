"""A GitHub Actions job's log: the end of it that the pages show, and where on github.com each of
its lines is.

A job's page, https://github.com/OWNER/REPO/actions/runs/RUN/job/JOB, takes the anchor
#step:N:L, which opens the log of step N (the step's `number` in the jobs API) at its line L. The
log GitHub serves (`Gateway.job_log`) is every step's log one after the other, and nothing in it
says where a step starts. So the step of a line, and its number within the step, are worked out
here.

How GitHub counts, from real logs (four failed jobs of jwoglom/TandemKit, on Linux and on macOS,
of 1,700 to 23,900 lines). For every ##[error] or ##[warning] line a step writes, GitHub leaves
an annotation on the path ".github" ("Process completed with exit code 1." is one), and that
annotation's start_line is the line's number within its step: the number GitHub's own links from
an annotation put in #step:N:L. In all six such annotations, the line's place in the whole log,
less start_line, plus one, was a "##[group]Run …" line written in the second its step started.
So:
- a step's line 1 is its "##[group]Run …" header, and lines are counted on from there;
- every line counts: "##[endgroup]", empty lines, and the rare line GitHub writes without a
  timestamp (the second line of a multi-line input or message);
- a skipped step writes nothing.

A line's place is found from such an annotation, the anchor. Its line in the log is the one
##[error]/##[warning]/##[notice] line that says its message (when exactly one annotation and
exactly one line say it), and its step starts start_line - 1 lines above. That is checked before
it is used: the start must be a "##[group]Run …" line (or lie above the part of the log that was
kept), and the timestamps of the start and of the anchor must fall within the times of one step
(the failed one, when the times of several cover them). Every line from the start to the anchor
is then in that step, at its distance from the start plus one. The exit-code annotation is the
last line of the failed step, so it places every error that step wrote, even when the step
started long before the kept end of a big log.

Neither the "Run" headers nor the clock is used alone, because neither is enough on its own: a
step that runs a composite action writes a "Run" header for each step of its own, a step GitHub
adds (setting up, clean-up) writes none, and the API gives a step's times in whole seconds, so
steps that follow one another share a second (a header was written up to 1.2 seconds after its
step's started_at). A step's times are taken as its started_at to the end of the second of its
completed_at.

What is not known: carriage returns are taken out and lines split at newlines, as GitHub's own
numbers bear out for those logs, but a log with lone carriage returns (progress bars) was not
seen. So a link names a line only when an anchor places it, and otherwise falls back: to the
failed step (#step:N), else to the job's page. Only the end of a big log is read
(github.live_pulls: its last 256 KiB, reading at most 32 MiB). An error above that is not there to
be found, and an annotation's message that is not in it falls back. Past 32 MiB the real end is
not read, so there is no exit-code anchor and every error falls back to the failed step.

An error that a compiler prints many times (Swift builds files in parallel, and each says it) is
linked at its first copy in the log: the earliest one that an anchor places, in the same step as
the copy the error list was read from. The list only reads the end of the log (`tail`), so
the copy it names may not be the first: `Locator._first_copy` looks above it, in the part of
the log that was kept. A copy above that, or outside the anchored step, is not placed, so the
earliest one that is placed is used, and if none is, the copy the list names; never a guessed
line.

A link is built from numbers and names checked here (`job_page`), never from the log's text.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from github.gateway import Annotation, CheckRun, JobLog, Step

from . import failures
from .checks import failed_step, is_failed_step
from .failures import Failure

TAIL_LINES = 80  # lines of the end of a log that are shown
MAX_TAIL_LINES = 1000

RUN_HEADER = "##[group]Run "  # the first line of a step that runs something
RUNNER_PATH = ".github"  # the path of the annotations GitHub leaves for ##[error] lines
_CLEANUP = "Post job cleanup."  # where GitHub's clean-up after a job's steps starts
_STAMP = re.compile(r"^\ufeff?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z ?")
_MARKS = {"failure": "##[error]", "warning": "##[warning]", "notice": "##[notice]"}

# The largest step number and line a link takes: more is not a job GitHub ran
MAX_STEP = 9999
MAX_LINE = 10**8


# ---------------------------------------------------------------- the lines


@dataclass(frozen=True)
class Line:
    text: str  # without its timestamp
    at: datetime | None  # None for a line GitHub wrote without one


def _line(raw: str) -> Line:
    match = _STAMP.match(raw)
    if match is None:
        return Line(raw, None)
    try:
        at = datetime.fromisoformat(match[1]).replace(tzinfo=UTC)
    except ValueError:  # not a time (a line without one may start with anything)
        return Line(raw, None)
    if match[2]:
        at += timedelta(microseconds=int(match[2][:6].ljust(6, "0")))
    return Line(raw[match.end() :], at)


def read(log: JobLog) -> tuple[Line, ...]:
    return tuple(_line(raw) for raw in log.lines)


@dataclass(frozen=True)
class Tail:
    start: int  # the index in JobLog.lines of the first line shown
    text: str  # the lines shown, without timestamps; "" for none


def tail(log: JobLog, max_lines: int = TAIL_LINES) -> Tail:
    """The last `max_lines` lines of a log that matter. A job's log ends with its clean-up (the
    checkout's "Post job cleanup.", orphan processes), so its very end rarely says why the job
    failed: it is ended after its last error line instead, or else just before the clean-up."""
    count = max_lines if isinstance(max_lines, int) else 0
    count = min(max(count, 1), MAX_TAIL_LINES)
    texts = [_STAMP.sub("", raw) for raw in log.lines]
    stop = len(texts)
    errors = [n for n, text in enumerate(texts) if text.startswith("##[error]")]
    if errors:
        stop = errors[-1] + 1
    else:
        cleanup = next((n for n, text in enumerate(texts) if text == _CLEANUP), None)
        if cleanup:
            stop = cleanup
    while stop and texts[stop - 1] == "":
        stop -= 1
    start = max(0, stop - count)
    return Tail(start, "\n".join(texts[start:stop]))


# ---------------------------------------------------------------- the job's page


_JOB_PAGE = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/(?P<repo>[A-Za-z0-9._-]{1,100})"
    r"/actions/runs/(?P<run>[1-9][0-9]{0,15})/job/(?P<job>[1-9][0-9]{0,15})"
)


@dataclass(frozen=True)
class JobPage:
    owner: str
    repo: str
    run_id: int
    job_id: int

    def url(self, step: int | None = None, line: int | None = None) -> str:
        page = (
            f"https://github.com/{self.owner}/{self.repo}"
            f"/actions/runs/{self.run_id:d}/job/{self.job_id:d}"
        )
        if step is None:
            return page
        if line is None:
            return f"{page}#step:{step:d}"
        return f"{page}#step:{step:d}:{line:d}"


def job_page(full_name: str, run: CheckRun) -> JobPage | None:
    """Where `run`, a GitHub Actions job of the repository `full_name`, is on github.com. None
    unless its address is exactly a job's page in that repository, with the run's own id."""
    if not run.is_actions or not isinstance(run.id, int):
        return None
    match = _JOB_PAGE.fullmatch(run.html_url or "")
    if match is None or match["repo"] in (".", ".."):
        return None
    if f"{match['owner']}/{match['repo']}".lower() != (full_name or "").lower():
        return None
    if int(match["job"]) != run.id:
        return None
    return JobPage(match["owner"], match["repo"], int(match["run"]), int(match["job"]))


# ---------------------------------------------------------------- links to lines


@dataclass(frozen=True)
class LogLink:
    url: str
    step: int | None = None  # the step it opens; None for the job's page
    step_name: str = ""
    line: int | None = None  # the line within that step; None when not known

    @property
    def place(self) -> str:
        """What it opens, in words: "line 911 of step 7 “Build” in the job log"."""
        if self.step is None:
            return "the job log"
        step = f"step {self.step} “{self.step_name}”" if self.step_name else f"step {self.step}"
        if self.line is None:
            return f"{step} in the job log"
        return f"line {self.line} of {step} in the job log"

    @property
    def title(self) -> str:
        place = self.place
        return place[:1].upper() + place[1:]


@dataclass(frozen=True)
class LinkedError:
    """An error, and where it is in its job's log (None when the job's page is not known)."""

    failure: Failure
    link: LogLink | None

    @property
    def title(self) -> str:
        if self.link is None:
            return self.failure.full_where
        if self.failure.full_where:
            return f"{self.failure.full_where}, {self.link.place}"
        return self.link.title


@dataclass(frozen=True)
class _Span:
    """Lines `start` to `last` are in `step`, line `start` being its line 1. `start` is below 0
    when the step started above the part of the log that was kept."""

    step: Step
    start: int
    last: int


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _within(step: Step, at: datetime) -> bool:
    """Whether `at` is in the step's time: from its started_at to the end of the second of its
    completed_at (the API gives both in whole seconds)."""
    if step.started_at is None or step.completed_at is None:
        return False
    begun = _utc(step.started_at).replace(microsecond=0)
    ended = _utc(step.completed_at).replace(microsecond=0) + timedelta(seconds=1)
    return begun <= at < ended


def _first_line(message: str) -> str:
    return message.strip().split("\n", 1)[0].strip()


def _mark(annotation: Annotation) -> str:
    """The line GitHub's runner wrote for one of its own annotations: "##[error]message"."""
    mark, first = _MARKS.get(annotation.level, ""), _first_line(annotation.message)
    return f"{mark}{first}" if mark and first else ""


class Locator:
    """Links into one job's log. `link_line` and `link_annotation` give the exact line, or None
    when it is not known; `link` (an error) and `link_or_fallback` (an annotation) give the
    fallback then. Every one gives None when the job's page is not known."""

    def __init__(
        self,
        page: JobPage | None,
        steps: Sequence[Step] | None,
        annotations: Sequence[Annotation] | None,
        log: JobLog | None,
    ) -> None:
        self.page = page
        steps = [s for s in steps or () if 0 < s.number <= MAX_STEP]
        self._failed = failed_step(steps)
        # the steps that wrote something
        self._steps = [s for s in steps if s.conclusion != "skipped" and s.started_at]
        self._lines = read(log) if log is not None else ()
        self._cut = log.cut if log is not None else False
        self._spans = self._anchor(annotations or ())
        self._said: dict[Failure, list[int]] | None = None  # see `_copies`

    # ---- the anchors

    def _anchor(self, annotations: Sequence[Annotation]) -> dict[str, _Span]:
        """The steps placed by GitHub's own annotations, by the line each was written as."""
        said: dict[str, list[Annotation]] = {}
        for annotation in annotations:
            mark = _mark(annotation)
            if mark and annotation.path == RUNNER_PATH and 0 < annotation.start_line <= MAX_LINE:
                said.setdefault(mark, []).append(annotation)
        written: dict[str, list[int]] = {}
        for n, line in enumerate(self._lines):
            if line.text.startswith("##[") and (text := line.text.rstrip()) in said:
                written.setdefault(text, []).append(n)
        spans = {}
        for mark, notes in said.items():
            where = written.get(mark, [])
            if len(notes) == 1 and len(where) == 1:
                span = self._span(where[0], notes[0])
                if span is not None:
                    spans[mark] = span
        return spans

    def _span(self, at: int, annotation: Annotation) -> _Span | None:
        start = at - (annotation.start_line - 1)
        if start < 0 and not self._cut:
            return None  # the whole log is here, so its start would have to be too
        if start >= 0 and not self._lines[start].text.startswith(RUN_HEADER):
            return None
        first, last = self._time(max(start, 0)), self._time(at)
        if first is None or last is None:
            return None
        steps = [s for s in self._steps if _within(s, first) and _within(s, last)]
        if len(steps) > 1 and annotation.level == "failure":
            steps = [s for s in steps if is_failed_step(s)]
        if len(steps) != 1:
            return None
        return _Span(steps[0], start, at)

    def _time(self, n: int) -> datetime | None:
        """When line `n` was written: its own timestamp, or the one of the line before it that
        has one (a line without is the continuation of that one), else of the next one."""
        lines = self._lines
        for k in range(n, -1, -1):
            if lines[k].at is not None:
                return lines[k].at
        return next((line.at for line in lines[n + 1 :] if line.at is not None), None)

    # ---- links

    def _link(self, step: Step | None = None, line: int | None = None) -> LogLink | None:
        if self.page is None:
            return None
        if step is None:
            return LogLink(self.page.url())
        if line is None or not 0 < line <= MAX_LINE:
            return LogLink(self.page.url(step.number), step.number, step.name)
        return LogLink(self.page.url(step.number, line), step.number, step.name, line)

    def fallback(self) -> LogLink | None:
        """The failed step, else the job's page."""
        return self._link(self._failed)

    def link_line(self, n: int) -> LogLink | None:
        """Line `n` of the log (an index into JobLog.lines), when an anchor places it."""
        if not 0 <= n < len(self._lines):
            return None
        places = {
            (span.step.number, n - span.start + 1): span.step
            for span in self._spans.values()
            if span.start <= n <= span.last
        }
        if len(places) != 1:
            return None  # none, or anchors that disagree
        (_, line), step = next(iter(places.items()))
        return self._link(step, line)

    def link_annotation(self, annotation: Annotation) -> LogLink | None:
        """The line an annotation was written from, when it is found and placed. GitHub's own
        annotations say their line; another's message and file:line are looked for in the log,
        and the first line found that an anchor places is the one."""
        if annotation.path == RUNNER_PATH:
            span = self._spans.get(_mark(annotation))
            return self._link(span.step, annotation.start_line) if span else None
        for n in self._find(annotation):
            if (found := self.link_line(n)) is not None:
                return found
        return None

    def _find(self, annotation: Annotation) -> list[int]:
        """The lines that say the annotation's message and its file:line (as a compiler or
        linter writes it, which GitHub turns into the annotation), else the one line
        "##[error]message" (a workflow command ::error file=…::message is written as that)."""
        message = _first_line(annotation.message)
        name = annotation.path.rsplit("/", 1)[-1]
        if not message or not name or annotation.start_line < 1:
            return []
        place = re.compile(rf"(?<![\w.-]){re.escape(name)}:{annotation.start_line:d}(?!\d)")
        said = [
            n
            for n, line in enumerate(self._lines)
            if message in line.text and place.search(line.text)
        ]
        if said:
            return said
        mark = _mark(annotation)
        said = [n for n, line in enumerate(self._lines) if mark and line.text.rstrip() == mark]
        return said if len(said) == 1 else []

    def _copies(self, failure: Failure) -> list[int]:
        """The lines of the log that say the same error, first to last. A compiler that builds
        files in parallel says one error once for each of them."""
        if self._said is None:
            self._said = {}
            for n, line in enumerate(self._lines):
                if "error" in line.text.lower() and (found := failures.parse_line(line.text)):
                    self._said.setdefault(found, []).append(n)
        return self._said.get(failure, [])

    def _first_copy(self, failure: Failure, index: int) -> LogLink | None:
        """The first copy of an error, above its line `index` in the log, that an anchor places:
        in the step that line is in (or, when it is not placed, the failed step). A copy above
        the kept end of the log is not there, and one outside the anchored step is not placed,
        so it is the earliest copy that can be placed exactly, or None."""
        own = self.link_line(index)
        step = own.step if own is not None else (self._failed.number if self._failed else None)
        for n in self._copies(failure):
            if n >= index:
                break
            found = self.link_line(n)
            if found is not None and (step is None or found.step == step):
                return found
        return None

    def link(self, failure: Failure) -> LogLink | None:
        """Where an error is in the log: the line of its first copy when known, else the
        fallback."""
        found = None
        if failure.log_index is not None:
            found = self._first_copy(failure, failure.log_index) or self.link_line(
                failure.log_index
            )
        elif failure.annotation is not None:
            found = self.link_annotation(failure.annotation)
        return found or self.fallback()

    def link_or_fallback(self, annotation: Annotation) -> LogLink | None:
        """Where an annotation is in the log: its line when known, else the fallback for an
        error, and the job's page for a warning or a notice (which may be in any step)."""
        found = self.link_annotation(annotation)
        if found is not None:
            return found
        return self.fallback() if annotation.level == "failure" else self._link()

    def errors(self, found: Sequence[Failure]) -> tuple[LinkedError, ...]:
        return tuple(LinkedError(failure, self.link(failure)) for failure in found)
