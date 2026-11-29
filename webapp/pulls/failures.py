"""Why a check failed, in a few lines: the errors it left, or else the ones at the end of its log.

Every failed step of a GitHub Actions job leaves the annotation "Process completed with exit code
N." (on the path ".github"), which says nothing the failure itself does not. Many tools, such as
Swift and Xcode on Linux, leave no annotation of their own and only write their errors to the log,
as `path:line:column: error: message`. So the errors worth showing are the annotations other than
GitHub's own, and when there are none, the error lines at the end of the log.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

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
        failure = Failure(path, annotation.start_line if path else 0, _short(message))
        found.setdefault((failure.path, failure.line, failure.message), failure)
    return tuple(found.values())


def from_log(log: str) -> tuple[Failure, ...]:
    """The distinct errors in a log, in the order they first appear: the ones that name a file,
    or when none does, the ones that do not. A compiler names the same error once for every
    file it compiles, so each is kept once."""
    with_file: dict[tuple[str, int, str], Failure] = {}
    without: dict[str, Failure] = {}
    for line in log.splitlines():
        if match := _FILE_ERROR.match(line):
            message = _short(match["message"])
            if _says_something(message):
                path = _WORKSPACE.sub("", match["path"].strip())
                failure = Failure(path, int(match["line"]), message)
                with_file.setdefault((path, failure.line, message), failure)
        elif match := _ERROR.match(line):
            message = _short(match["message"])
            if _says_something(message):
                without.setdefault(message, Failure("", 0, message))
    return tuple((with_file or without).values())
