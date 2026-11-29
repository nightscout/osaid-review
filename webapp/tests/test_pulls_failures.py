"""Why a check failed: the annotations that say something, else the errors in its log."""

from github.gateway import Annotation
from pulls import failures
from pulls.failures import Failure


def test_githubs_own_exit_code_annotation_is_left_out_and_the_others_kept():
    found = failures.from_annotations(
        [
            Annotation(".github", 1472, 1472, "failure", "Process completed with exit code 1."),
            Annotation("Sources/A.swift", 3, 3, "failure", "Line is too long"),
            Annotation("Sources/A.swift", 3, 3, "failure", "Line is too long"),
            Annotation(".github", 9, 9, "failure", "The job ran out of disk space"),
            Annotation("Sources/B.swift", 4, 4, "warning", "Unused variable"),
        ]
    )
    assert found == (
        Failure("Sources/A.swift", 3, "Line is too long"),
        Failure("", 0, "The job ran out of disk space"),  # GitHub's, but it says something
    )


def test_compiler_and_test_errors_in_a_log_with_the_checkout_folder_taken_off():
    log = "\n".join(
        [
            "/__w/ExampleKit/ExampleKit/Sources/Clock.swift:12:9: error: cannot find 'zone'",
            "/home/runner/work/ExampleKit/ExampleKit/Tests/ClockTests.swift:40: error:"
            " -[ClockTests testZone] : XCTAssertEqual failed",
            "/Users/someone/actions-runner/_work/Example/Example/App/Main.swift:7:1: fatal error:"
            " module 'Kit' not found",
            "Sources/Lint.swift:3:1: error: Trailing Whitespace Violation",
            "/__w/ExampleKit/ExampleKit/Sources/Clock.swift:12:9: error: cannot find 'zone'",
            "    |         `- error: cannot find 'zone'",
            " 12 |     let x = f(error: e)",
            "warning: something else",
            "##[error]Process completed with exit code 1.",
        ]
    )
    assert [(f.full_where, f.message) for f in failures.from_log(log)] == [
        ("Sources/Clock.swift:12", "cannot find 'zone'"),
        ("Tests/ClockTests.swift:40", "-[ClockTests testZone] : XCTAssertEqual failed"),
        ("App/Main.swift:7", "module 'Kit' not found"),
        ("Sources/Lint.swift:3", "Trailing Whitespace Violation"),
    ]
    assert failures.from_log(log)[0].where == "Clock.swift:12"


def test_errors_that_name_no_file_are_shown_only_when_none_does():
    log = "\n".join(
        [
            "xcodebuild: error: Unable to find a destination matching the provided destination",
            "error: Dependencies could not be resolved",
            "Error: Process completed with exit code 65.",
            "##[error]The operation was canceled.",
        ]
    )
    found = failures.from_log(log)
    assert [(f.where, f.message) for f in found] == [
        ("", "Unable to find a destination matching the provided destination"),
        ("", "Dependencies could not be resolved"),
        ("", "The operation was canceled."),
    ]
    with_file = log + "\nSources/A.swift:1:1: error: broken"
    assert [f.message for f in failures.from_log(with_file)] == ["broken"]


def test_nothing_from_a_log_with_no_errors_and_long_messages_are_cut():
    assert failures.from_log("") == ()
    assert failures.from_log("Build succeeded.\n##[error]Process completed with exit code 2.") == ()
    long = failures.from_log("A.swift:1:1: error: " + "x" * 500)[0].message
    assert len(long) == failures.MAX_MESSAGE and long.endswith("…")


def test_each_error_keeps_where_it_was_read_without_that_making_it_another_error():
    log = "a\nSources/A.swift:1:1: error: broken\nb\nSources/A.swift:1:1: error: broken"
    (found,) = failures.from_log(log, start=40)
    assert found.log_index == 41  # its first line, in the whole job log
    assert found == Failure("Sources/A.swift", 1, "broken")
    note = Annotation("Sources/A.swift", 3, 3, "failure", "Line is too long")
    (from_note,) = failures.from_annotations([note])
    assert from_note.annotation is note and from_note.log_index is None


def test_one_line_is_read_as_the_same_error_wherever_it_is_written():
    where = "/__w/Kit/Kit/Sources/A.swift:1:1: error: broken"
    assert failures.parse_line(where, 5) == Failure("Sources/A.swift", 1, "broken")
    assert failures.parse_line(where, 5).log_index == 5
    assert failures.parse_line("##[error]broken") == Failure("", 0, "broken")
    assert failures.parse_line("##[error]Process completed with exit code 1.") is None
    assert failures.parse_line("Compiling A.swift") is None
