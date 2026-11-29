"""Why a check failed, in a few lines: the errors it left, or else the ones at the end of its log.

Every failed step of a GitHub Actions job leaves the annotation "Process completed with exit code
N." (on the path ".github"), which says nothing the failure itself does not. Many tools, such as
Swift and Xcode on Linux, leave no annotation of their own and only write their errors to the log,
as `path:line:column: error: message`. So the errors worth showing are the annotations other than
GitHub's own, and when there are none, the error lines at the end of the log.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from github.gateway import Annotation

MAX_MESSAGE = 240  # characters of an error's message shown

_EXIT_CODE = re.compile(r"Process completed with exit code \d+\.?", re.IGNORECASE)
# path:line[:column]: [fatal] error: message, as compilers, linkers and XCTest write them
_FILE_ERROR = re.compile(
    r"^\s*(?P<path>[^\s:|][^:|]*?):(?P<line>\d+)(?::\d+)?:\s*(?:fatal\s+)?error:\s*(?P<message>\S.*)$"
)
# An error that names no file: GitHub's own ##[error] lines, and "error: …" or "tool: error: …"
_ERROR = re.compile(
    r"^(?:##\[error\]|(?:[\w.-]+:\s+)?(?:fatal\s+)?error:\s*)(?P<message>\S.*)$", re.IGNORECASE
)
# The checkout folder on GitHub's runners (/__w/Repo/Repo/, /home/runner/work/Repo/Repo/) and on
# self-hosted ones (…/_work/Repo/Repo/), which comes before the paths in a log
_WORKSPACE = re.compile(r"^.*?/(?:__w|_work|work)/([^/]+)/\1/")


@dataclass(frozen=True)
class Failure:
    path: str  # relative to the repository, "" when the error names no file
    line: int
    message: str
    # Where it was read, for finding its line in the job's log (pulls.joblog); not part of what
    # the error is, so two Failures that say the same are equal
    log_index: int | None = field(default=None, compare=False)  # its first line in JobLog.lines
    annotation: Annotation | None = field(default=None, compare=False)

    @property
    def file(self) -> str:
        """The file's name without its folders: "TandemPumpManager.swift"."""
        return self.path.rsplit("/", 1)[-1]

    @property
    def where(self) -> str:
        """The file's name and the line: "TandemPumpManager.swift:2172"; "" for no file."""
        return f"{self.file}:{self.line}" if self.path else ""

    @property
    def full_where(self) -> str:
        return f"{self.path}:{self.line}" if self.path else ""


def _says_something(message: str) -> bool:
    return bool(message) and not _EXIT_CODE.fullmatch(message)


def _short(message: str) -> str:
    message = message.strip()
    return message if len(message) <= MAX_MESSAGE else message[: MAX_MESSAGE - 1] + "…"


def from_annotations(annotations: Iterable[Annotation]) -> tuple[Failure, ...]:
    """The failure annotations, without GitHub's own exit-code one."""
    found: dict[tuple[str, int, str], Failure] = {}
    for annotation in annotations:
        message = annotation.message.strip()
        if annotation.level != "failure" or not _says_something(message):
            continue
        path = "" if annotation.path == ".github" else annotation.path
        line = annotation.start_line if path else 0
        failure = Failure(path, line, _short(message), annotation=annotation)
        found.setdefault((failure.path, failure.line, failure.message), failure)
    return tuple(found.values())


def _parse(line: str, index: int | None) -> tuple[Failure, bool] | None:
    """The error one line of a log says, if it says one, and whether it names a file."""
    if match := _FILE_ERROR.match(line):
        message = _short(match["message"])
        if _says_something(message):
            path = _WORKSPACE.sub("", match["path"].strip())
            return Failure(path, int(match["line"]), message, log_index=index), True
    elif match := _ERROR.match(line):
        message = _short(match["message"])
        if _says_something(message):
            return Failure("", 0, message, log_index=index), False
    return None


def parse_line(line: str, index: int | None = None) -> Failure | None:
    """The error one line of a log says, if it says one (`index` being the line's place in the
    job log, for the Failure's log_index)."""
    parsed = _parse(line, index)
    return parsed[0] if parsed else None


def from_log(log: str, start: int = 0) -> tuple[Failure, ...]:
    """The distinct errors in a log, in the order they first appear: the ones that name a file,
    or when none does, the ones that do not. A compiler names the same error once for every
    file it compiles, so each is kept once, with the first line that says it (`start` being the
    index of the log's first line in the whole job log, pulls.joblog.Tail.start). That line is
    the first in `log`; pulls.joblog.Locator looks above it for an earlier copy to link to."""
    with_file: dict[tuple[str, int, str], Failure] = {}
    without: dict[str, Failure] = {}
    for n, line in enumerate(log.split("\n"), start):
        if (parsed := _parse(line, n)) is None:
            continue
        failure, names_file = parsed
        if names_file:
            with_file.setdefault((failure.path, failure.line, failure.message), failure)
        else:
            without.setdefault(failure.message, failure)
    return tuple((with_file or without).values())
