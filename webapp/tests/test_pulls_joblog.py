"""Where a line of a job's log is on github.com (pulls.joblog): the step that wrote it and its
line within the step, the fallbacks when that is not known, and the addresses links are made of.

The sample log is invented, in the shape of real GitHub Actions logs: a timestamp before every
line but the continuation of a multi-line value, GitHub's own steps with no "Run" line, a
composite action that writes a "Run" line for each of its steps, and the runner's exit-code line
that GitHub's ".github" annotation names by its line within the step.
"""

from datetime import UTC, datetime

import pytest

from github.gateway import Annotation, CheckRun, JobLog, Step
from pulls import failures, joblog
from pulls.failures import Failure
from pulls.joblog import JobPage, Locator, job_page

REPO = "example-org/ExampleKit"
PAGE_URL = f"https://github.com/{REPO}/actions/runs/5100000001/job/6200000002"
PAGE = JobPage("example-org", "ExampleKit", 5100000001, 6200000002)

SAMPLE = [
    "\ufeff2026-03-02T10:00:01.1000000Z Current runner version: '2.330.0'",  # step 1
    "2026-03-02T10:00:01.2000000Z ##[group]Runner Image",
    "2026-03-02T10:00:01.2100000Z Image: ubuntu-24.04",
    "2026-03-02T10:00:01.2200000Z ##[endgroup]",
    "2026-03-02T10:00:02.9000000Z Complete job name: build",
    "2026-03-02T10:00:03.1000000Z ##[group]Run actions/checkout@v6",  # step 2
    "2026-03-02T10:00:03.1100000Z with:",
    "2026-03-02T10:00:03.1200000Z   repository: example-org/ExampleKit",
    "2026-03-02T10:00:03.1300000Z ##[endgroup]",
    "2026-03-02T10:00:04.5000000Z ##[group]Fetching the repository",
    "2026-03-02T10:00:04.6000000Z ##[endgroup]",
    "2026-03-02T10:00:05.2000000Z ##[group]Run ./.github/actions/toolchain",  # step 3
    "2026-03-02T10:00:05.2100000Z ##[endgroup]",
    "2026-03-02T10:00:05.2200000Z ##[group]Run swift --version",  # its own step's "Run" line
    "2026-03-02T10:00:05.2300000Z swift --version",
    "2026-03-02T10:00:05.2400000Z ##[endgroup]",
    "2026-03-02T10:00:06.9000000Z Swift version 6.1",
    "2026-03-02T10:00:07.3000000Z ##[group]Run swift build --build-tests",  # step 4, its line 1
    "2026-03-02T10:00:07.3100000Z swift build --build-tests",  # 2
    "2026-03-02T10:00:07.3200000Z env:",  # 3
    "2026-03-02T10:00:07.3300000Z   SWIFT_FLAGS: -Xswiftc",  # 4
    "-warnings-as-errors",  # 5: the value's second line, which GitHub writes with no timestamp
    "2026-03-02T10:00:07.3400000Z ##[endgroup]",  # 6
    "2026-03-02T10:00:09.0000000Z [1/9] Compiling ExampleKit Clock.swift",  # 7
    "2026-03-02T10:00:11.1000000Z /__w/ExampleKit/ExampleKit/Sources/ExampleKit/Clock.swift:12:9:"
    " error: cannot find 'zone' in scope",  # 8
    "2026-03-02T10:00:11.1100000Z  12 |     let offset = zone.offset",  # 9
    "2026-03-02T10:00:11.1200000Z    |                  `- error: cannot find 'zone' in scope",
    "2026-03-02T10:00:11.1300000Z ",  # 11: an empty line counts too
    "2026-03-02T10:00:11.9000000Z /__w/ExampleKit/ExampleKit/Sources/ExampleKit/Pump.swift:40:5:"
    " error: missing return in instance method",  # 12
    "2026-03-02T10:00:12.0100000Z ##[error]Process completed with exit code 1.",  # 13
    "2026-03-02T10:00:12.0300000Z ##[group]Run actions/upload-artifact@v7",  # step 6, line 1
    "2026-03-02T10:00:12.0400000Z with:",
    "2026-03-02T10:00:12.0500000Z   path: build.log",
    "2026-03-02T10:00:12.0600000Z ##[endgroup]",
    "2026-03-02T10:00:12.2000000Z ##[warning]No files were found with the provided path: build.log."
    " No artifacts will be uploaded.",  # 5
    "2026-03-02T10:00:12.4000000Z Post job cleanup.",  # step 7
    "2026-03-02T10:00:12.5000000Z [command]/usr/bin/git version",
    "2026-03-02T10:00:13.1000000Z Cleaning up orphan processes",  # step 8
]
BUILD_HEADER = 17  # the index of step 4's "Run" line


def at(second: int) -> datetime:
    return datetime(2026, 3, 2, 10, 0, second, tzinfo=UTC)


STEPS = [
    Step(1, "Set up job", "completed", "success", at(1), at(3)),
    Step(2, "Check out", "completed", "success", at(3), at(5)),
    Step(3, "Set up the toolchain", "completed", "success", at(5), at(7)),
    Step(4, "Build", "completed", "failure", at(7), at(12)),
    Step(5, "Run tests", "completed", "skipped", at(12), at(12)),
    Step(6, "Upload logs (on failure)", "completed", "success", at(12), at(12)),
    Step(14, "Post Check out", "completed", "success", at(12), at(13)),
    Step(15, "Complete job", "completed", "success", at(13), at(13)),
]
EXIT = Annotation(".github", 13, 13, "failure", "Process completed with exit code 1.")
NO_FILES = Annotation(
    ".github",
    5,
    5,
    "warning",
    "No files were found with the provided path: build.log. No artifacts will be uploaded.",
)


def sample(lines=SAMPLE, cut=False) -> JobLog:
    return JobLog(tuple(lines), cut)


def errors_of(log: JobLog) -> tuple[Failure, ...]:
    end = joblog.tail(log)
    return failures.from_log(end.text, end.start)


def links(locator: Locator, log: JobLog) -> list[str]:
    return [locator.link(failure).url for failure in errors_of(log)]


# ---------------------------------------------------------------- reading the log


def test_lines_keep_their_place_and_lose_their_timestamps():
    lines = joblog.read(sample())
    assert len(lines) == len(SAMPLE)
    assert lines[0] == joblog.Line(
        "Current runner version: '2.330.0'", at(1).replace(microsecond=100000)
    )
    assert lines[21] == joblog.Line("-warnings-as-errors", None)
    assert lines[27] == joblog.Line("", at(11).replace(microsecond=130000))
    assert joblog.read(JobLog(("2026-03-02T10:00:01.1234567Z x",), False))[0].at == at(1).replace(
        microsecond=123456
    )
    # a line without a timestamp may start with what only looks like one
    assert joblog.read(JobLog(("2026-99-99T99:99:99.0Z x",), False))[0].at is None


def test_the_end_of_the_log_says_where_it_starts():
    end = joblog.tail(sample(), 3)
    assert end.start == 27  # the three lines up to the last error line
    assert end.text.split("\n") == [
        "",
        "/__w/ExampleKit/ExampleKit/Sources/ExampleKit/Pump.swift:40:5: error: missing return in"
        " instance method",
        "##[error]Process completed with exit code 1.",
    ]
    assert joblog.tail(sample()).start == 0  # the whole of a short log


# ---------------------------------------------------------------- the step and the line


def test_an_error_is_placed_in_its_step_by_githubs_exit_code_annotation():
    locator = Locator(PAGE, STEPS, [EXIT, NO_FILES], sample())
    found = errors_of(sample())
    assert [(f.where, f.log_index) for f in found] == [
        ("Clock.swift:12", 24),
        ("Pump.swift:40", 28),
    ]
    assert links(locator, sample()) == [f"{PAGE_URL}#step:4:8", f"{PAGE_URL}#step:4:12"]
    # line N of step 4 is the Nth line from its "Run" line, which says the error
    for failure, line in zip(found, (8, 12), strict=True):
        assert failure.message in SAMPLE[BUILD_HEADER + line - 1]
    link = locator.link(found[0])
    assert (link.step, link.step_name, link.line) == (4, "Build", 8)
    assert link.place == "line 8 of step 4 “Build” in the job log"


def test_githubs_own_annotation_links_to_the_line_it_names():
    locator = Locator(PAGE, STEPS, [EXIT], sample())
    assert locator.link_annotation(EXIT).url == f"{PAGE_URL}#step:4:13"
    errors = failures.from_annotations(
        [Annotation(".github", 13, 13, "failure", "Process completed with exit code 1.")]
    )
    assert errors == ()  # it says nothing the failure does not: never listed as an error


def test_the_start_of_a_big_log_need_not_be_there():
    # only the end was kept: the step started above it, and the anchor still places the errors
    kept = sample(SAMPLE[23:], cut=True)
    locator = Locator(PAGE, STEPS, [EXIT], kept)
    assert links(locator, kept) == [f"{PAGE_URL}#step:4:8", f"{PAGE_URL}#step:4:12"]


def test_a_step_that_runs_a_composite_action_is_placed_from_its_own_first_line():
    lines = [*SAMPLE[:16], "2026-03-02T10:00:06.0000000Z ##[error]swift is not installed"]
    steps = [*STEPS[:2], Step(3, "Set up the toolchain", "completed", "failure", at(5), at(6))]
    note = Annotation(".github", 6, 6, "failure", "swift is not installed")  # line 1 is index 11
    locator = Locator(PAGE, steps, [note], sample(lines))
    assert locator.link_annotation(note).url == f"{PAGE_URL}#step:3:6"
    (error,) = failures.from_annotations([note])
    assert locator.link(error).url == f"{PAGE_URL}#step:3:6"


def test_an_annotation_on_a_file_is_found_by_its_message_and_its_file_and_line():
    lines = [*SAMPLE]
    lines[28] = (
        "2026-03-02T10:00:11.9000000Z Sources/ExampleKit/Pump.swift:40:5: error: Missing Return"
        " Violation: missing return in instance method (missing_return)"
    )
    note = Annotation(
        "Sources/ExampleKit/Pump.swift",
        40,
        40,
        "failure",
        "missing return in instance method (missing_return)",
    )
    locator = Locator(PAGE, STEPS, [note, EXIT], sample(lines))
    (error,) = failures.from_annotations([note, EXIT])
    assert locator.link(error).url == f"{PAGE_URL}#step:4:12"


def test_a_workflow_commands_error_is_found_by_its_one_line():
    # ::error file=…,line=40::message is written to the log as ##[error]message
    lines = [*SAMPLE]
    lines[28] = "2026-03-02T10:00:11.9000000Z ##[error]Unused variable 'offset'"
    note = Annotation(
        "Sources/ExampleKit/Clock.swift", 40, 40, "failure", "Unused variable 'offset'"
    )
    locator = Locator(PAGE, STEPS, [note, EXIT], sample(lines))
    assert locator.link_annotation(note).url == f"{PAGE_URL}#step:4:12"
    lines[23] = lines[28]  # said twice: which one is this annotation's is not known
    locator = Locator(PAGE, STEPS, [note, EXIT], sample(lines))
    assert locator.link_annotation(note) is None
    assert locator.link_or_fallback(note).url == f"{PAGE_URL}#step:4"


@pytest.mark.parametrize(
    "written",
    [
        "Sources/LastPump.swift:40:5: error: missing return",  # another file's name ends so
        "Sources/Pump.swift:401:5: error: missing return",  # another line starts so
        "Sources/Pump.swift:40:5: warning: unreachable code",  # another message
    ],
)
def test_an_annotation_is_not_matched_to_a_line_about_something_else(written):
    lines = [*SAMPLE]
    lines[28] = f"2026-03-02T10:00:11.9000000Z {written}"
    note = Annotation("Sources/Pump.swift", 40, 40, "failure", "missing return")
    locator = Locator(PAGE, STEPS, [note, EXIT], sample(lines))
    assert locator.link_annotation(note) is None


# ---------------------------------------------------------------- the fallbacks


def test_with_no_annotation_to_place_it_an_error_links_to_the_failed_step():
    # the "Run" lines and the clock alone are not trusted: step 3 wrote two "Run" lines
    locator = Locator(PAGE, STEPS, [], sample())
    assert links(locator, sample()) == [f"{PAGE_URL}#step:4", f"{PAGE_URL}#step:4"]
    assert locator.link(errors_of(sample())[0]).place == "step 4 “Build” in the job log"


def test_with_no_log_an_error_links_to_the_failed_step():
    locator = Locator(PAGE, STEPS, [EXIT], None)
    assert (
        locator.link(Failure("Sources/A.swift", 1, "x", log_index=24)).url == f"{PAGE_URL}#step:4"
    )


def test_with_no_failed_step_an_error_links_to_the_job_page():
    passed = [
        Step(s.number, s.name, s.status, "success", s.started_at, s.completed_at) for s in STEPS
    ]
    locator = Locator(PAGE, passed, [], sample())
    link = locator.link(errors_of(sample())[0])
    assert (link.url, link.place, link.title) == (PAGE_URL, "the job log", "The job log")


@pytest.mark.parametrize(
    "case",
    [
        "not on a Run line",
        "above a whole log",
        "outside the step's time",
        "said twice",
        "noted twice",
    ],
)
def test_an_anchor_that_does_not_fit_places_nothing(case):
    lines, notes, steps, cut = [*SAMPLE], [EXIT], STEPS, False
    if case == "not on a Run line":
        notes = [Annotation(".github", 12, 12, "failure", EXIT.message)]  # one line out
    elif case == "above a whole log":
        notes = [Annotation(".github", 400, 400, "failure", EXIT.message)]
    elif case == "outside the step's time":
        steps = [*STEPS[:3], Step(4, "Build", "completed", "failure", at(8), at(12)), *STEPS[4:]]
    elif case == "said twice":
        lines.insert(25, lines[29])
    elif case == "noted twice":
        notes = [EXIT, Annotation(".github", 2, 2, "failure", EXIT.message)]
    locator = Locator(PAGE, steps, notes, sample(lines, cut))
    assert links(locator, sample(lines, cut)) == [f"{PAGE_URL}#step:4", f"{PAGE_URL}#step:4"]


def test_a_line_after_the_anchor_is_not_placed_by_it():
    locator = Locator(PAGE, STEPS, [EXIT], sample())
    assert locator.link_line(29).url == f"{PAGE_URL}#step:4:13"  # the anchor itself
    assert locator.link_line(30) is None  # the next step's first line
    assert locator.link_line(len(SAMPLE)) is None and locator.link_line(-1) is None


def test_a_warning_that_cannot_be_placed_links_to_the_job_page_not_the_failed_step():
    # its step shares its one second with three others: which one wrote it is not known
    locator = Locator(PAGE, STEPS, [EXIT, NO_FILES], sample())
    assert locator.link_annotation(NO_FILES) is None
    assert locator.link_or_fallback(NO_FILES).url == PAGE_URL


def test_a_step_number_or_line_out_of_bounds_is_not_linked():
    steps = [Step(0, "Build", "completed", "failure", at(7), at(12))]
    assert Locator(PAGE, steps, [EXIT], sample()).fallback().url == PAGE_URL
    huge = Annotation(".github", 10**9, 10**9, "failure", EXIT.message)
    assert Locator(PAGE, STEPS, [huge], sample()).link_annotation(huge) is None


def test_without_a_job_page_there_are_no_links():
    locator = Locator(None, STEPS, [EXIT], sample())
    assert locator.link(errors_of(sample())[0]) is None
    assert locator.fallback() is None and locator.link_or_fallback(EXIT) is None
    linked = locator.errors(errors_of(sample()))[0]
    assert linked.link is None and linked.title == "Sources/ExampleKit/Clock.swift:12"


# ---------------------------------------------------------------- the addresses


def run_at(url: str, job_id: int = 6200000002, is_actions: bool = True) -> CheckRun:
    return CheckRun(job_id, "build", "CI", "completed", "failure", None, None, url, is_actions, 1)


def test_a_job_page_is_rebuilt_from_its_checked_parts():
    page = job_page(REPO, run_at(PAGE_URL))
    assert page == PAGE
    assert page.url() == PAGE_URL
    assert page.url(4) == f"{PAGE_URL}#step:4"
    assert page.url(4, 8) == f"{PAGE_URL}#step:4:8"
    assert job_page("EXAMPLE-ORG/examplekit", run_at(PAGE_URL)) == PAGE  # names, in any case


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002",
        "https://github.com.evil.example/example-org/ExampleKit/actions/runs/5100000001/job/6200000002",
        "https://evil.example/example-org/ExampleKit/actions/runs/5100000001/job/6200000002",
        "https://github.com/example-org/OtherKit/actions/runs/5100000001/job/6200000002",
        "https://github.com/other-org/ExampleKit/actions/runs/5100000001/job/6200000002",
        "https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000003",
        "https://github.com/example-org/ExampleKit/actions/runs/0510/job/6200000002",
        "https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002/",
        "https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002#step:1:1",
        "https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002?x=1",
        "https://github.com/example-org/ExampleKit/actions/runs/51e3/job/6200000002",
        "https://github.com/example-org/../actions/runs/5100000001/job/6200000002",
        "https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002\n",
        " https://github.com/example-org/ExampleKit/actions/runs/5100000001/job/6200000002",
        "javascript:alert(1)//github.com/example-org/ExampleKit/actions/runs/1/job/6200000002",
        "https://github.com/example-org/ExampleKit/pull/1",
    ],
)
def test_anything_but_the_jobs_own_page_in_the_repository_gives_no_links(url):
    assert job_page(REPO, run_at(url)) is None


def test_a_check_that_is_not_an_actions_job_gives_no_links():
    assert job_page(REPO, run_at(PAGE_URL, is_actions=False)) is None
    assert job_page("example-org/..", run_at(PAGE_URL.replace("ExampleKit", ".."))) is None
