# ruff: noqa: E501, S311  (long log lines read better whole; the random numbers only pick invented text)
"""Invents the commits, files, conversation and checks of a fixture pull request from its name.

Every pull request in fixtures/github.toml that has no hand-written history (see
fixture_hand.py) gets one made here. The generator is seeded with "repo#number", so the same
pull request is the same in every process and every run: no clock, no hash randomisation. Times
are measured back from the pull request's `updated_at` (and, for a check that is still running,
from `now`), so the demo keeps looking recent however long ago it was written.

To stay consistent without a model of file contents, each file is changed by exactly one commit.
A range of commits then changes the union of its commits' files, with the patches unchanged.
Nothing here describes anything but what an interface shows.
"""

import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .fixture_records import (
    PullRecord,
    assemble,
    author_name,
    body_to_html,
    file_change,
    file_list,
    stable_number,
    stable_sha,
)
from .gateway import CLOSED as CLOSED_EVENT
from .gateway import (
    COMMENT,
    MERGED,
    REVIEW,
    Annotation,
    CheckRun,
    Commit,
    CommitChecks,
    FileChange,
    PullInfo,
    ReviewThread,
    StatusContext,
    Step,
    ThreadComment,
    TimelineEvent,
)

# ---------------------------------------------------------------- the files a commit may change


@dataclass(frozen=True)
class FileRecipe:
    path: str
    status: str  # added or modified
    patch: str
    anchor: int  # the new-file line number of an added line
    message: str  # a commit title that fits this change


def _hunk(start: int, heading: str, lines: list[str]) -> tuple[str, int]:
    """The patch of one hunk that begins at line `start` of both files, and the new line number
    of its first added line."""
    old = sum(line[0] in " -" for line in lines)
    new = sum(line[0] in " +" for line in lines)
    anchor, number = 0, start
    for line in lines:
        if line[0] == "+" and not anchor:
            anchor = number
        if line[0] in " +":
            number += 1
    return f"@@ -{start},{old} +{start},{new} @@{heading}\n" + "\n".join(lines), anchor


def _new_file(lines: list[str]) -> str:
    return f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + line for line in lines)


ROWS = (
    ("Status", "Status", "Pump status"),
    ("Reservoir", "Reservoir", "Insulin remaining"),
    ("Battery", "Battery", "Battery level"),
    ("BasalRates", "Basal rates", "Basal schedule"),
    ("Alerts", "Alerts", "Alert settings"),
    ("Display", "Display", "Display options"),
)


def _module(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", repo.split("/", 1)[1])


def _swift_row(rng: random.Random, repo: str) -> FileRecipe:
    row, old, new = rng.choice(ROWS)
    patch, anchor = _hunk(
        rng.randint(8, 40),
        f" struct {row}Row: View {{",
        [
            "     var body: some View {",
            "         HStack {",
            f'-            Text("{old}")',
            f'+            Text("{new}")',
            "             Spacer()",
            "             Text(value)",
        ],
    )
    return FileRecipe(
        f"{_module(repo)}/Settings/{row}Row.swift",
        "modified",
        patch,
        anchor,
        f"Reword the {old.lower()} row label",
    )


def _swift_test(rng: random.Random, repo: str) -> FileRecipe:
    row, old, new = rng.choice(ROWS)
    module = _module(repo)
    lines = [
        "import XCTest",
        f"@testable import {module}",
        "",
        f"final class {row}RowTests: XCTestCase {{",
        "    func testTheLabelIsShown() {",
        f'        let row = {row}Row(value: "Ok")',
        f'        XCTAssertEqual(row.labelForTesting, "{new}")',
        "    }",
        "}",
    ]
    return FileRecipe(
        f"{module}Tests/{row}RowTests.swift",
        "added",
        _new_file(lines),
        5,
        f"Add a test for the {old.lower()} row",
    )


def _markdown(rng: random.Random, repo: str) -> FileRecipe:
    old, new = rng.choice(
        (
            ("The settings screen lists each device on its own row.",
             "The settings screen lists each device on its own row, with its status."),
            ("Open the menu and pick a screen.",
             "Open the menu, then pick a screen from the list."),
            ("Changes apply as soon as you leave the screen.",
             "Changes apply as soon as you leave the screen; there is no save button."),
        )
    )  # fmt: skip
    patch, anchor = _hunk(
        rng.randint(5, 30),
        "",
        [" ## Settings", " ", f"-{old}", f"+{new}", " ", " See the next section for the rows."],
    )
    return FileRecipe(
        rng.choice(("README.md", "docs/settings.md")),
        "modified",
        patch,
        anchor,
        "Update the settings notes",
    )


def _yaml(rng: random.Random, repo: str) -> FileRecipe:
    old, new = "16.0", rng.choice(("16.1", "16.2", "16.3"))
    patch, anchor = _hunk(
        rng.randint(12, 30),
        " jobs:",
        [
            "     steps:",
            "       - uses: actions/checkout@v4",
            "       - name: Select Xcode",
            f"-        run: sudo xcode-select -s /Applications/Xcode_{old}.app",
            f"+        run: sudo xcode-select -s /Applications/Xcode_{new}.app",
            "       - name: Build",
        ],
    )
    return FileRecipe(
        ".github/workflows/ci.yml", "modified", patch, anchor, f"Move the CI jobs to Xcode {new}"
    )


def _strings(rng: random.Random, repo: str) -> FileRecipe:
    patch, anchor = _hunk(
        rng.randint(3, 20),
        "",
        [
            ' "Status" = "Status";',
            '+"Last contact" = "Last contact";',
            '+"Waiting for pump" = "Waiting for pump";',
            ' "Reservoir" = "Reservoir";',
        ],
    )
    return FileRecipe(
        f"{_module(repo)}/Resources/en.lproj/Localizable.strings",
        "modified",
        patch,
        anchor,
        "Add strings for the new row",
    )


def _typescript(rng: random.Random, repo: str) -> FileRecipe:
    patch, anchor = _hunk(
        rng.randint(10, 60),
        "",
        [
            " export function keepRange(tab: string, range: DateRange): DateRange {",
            "-  return defaultRange(tab);",
            "+  return range;",
            " }",
        ],
    )
    return FileRecipe(
        "src/reports/dateRange.ts",
        "modified",
        patch,
        anchor,
        "Keep the picked range when the tab changes",
    )


RECIPES = (_swift_row, _swift_test, _markdown, _yaml, _strings, _typescript)
COMMIT_BODIES = (
    "The other rows are unchanged.",
    "Checked on a small phone and a large one.",
    "No change to what the other screens show.",
)

# ---------------------------------------------------------------- what people say

COMMENTS = (
    "Thanks for this. I tried it on a small phone and the layout holds.",
    "Could you add a line to the description about what changes on screen?",
    "I compared the screen before and after; the rows read well.",
    "Rebased on the latest branch, no conflicts.",
)
REVIEW_BODIES = {
    "approved": "Looks right to me.",
    "commented": "A couple of questions on the code.",
    "changes_requested": "The label wraps on a small phone. Could it be shorter?",
}
THREAD_COMMENTS = (
    "Should this live next to the other rows?",
    "Is there a test that covers this line?",
    "Could this use the shared label instead?",
)
THREAD_REPLIES = ("Good point, changed.", "It is covered by the test in this pull request.")
PEOPLE = ("another-example", "example-dev", "sample-contributor")

# ---------------------------------------------------------------- checks

# (workflow, job, steps between checkout and the last, the last step, the step after, seconds)
JOBS = (
    ("lint", "SwiftLint", "Install SwiftLint", "Run SwiftLint", "Upload the report", (50, 100)),
    ("build", "App (iOS 18)", "Select Xcode", "Build", "Archive the build log", (300, 520)),
    ("test", "unit tests", "Select Xcode", "Run tests", "Upload test results", (200, 330)),
    ("CodeQL", "analyze (swift)", "Initialize CodeQL", "Perform analysis", "Upload results", (480, 650)),
)  # fmt: skip


def _pick_scenario(roll: float, is_head: bool, open_: bool) -> str:
    """How a commit's checks stand, from a number in [0, 1). A pull request that is not open
    has nothing still running."""
    if is_head:
        if roll < 0.30:
            return "passed"
        if roll < 0.50:
            return "failed"
        if roll < 0.72:
            return "running" if open_ else "passed"
        return "passed" if roll < 0.88 else "none"
    if roll < 0.55:
        return "passed"
    return "failed" if roll < 0.85 else "none"


@dataclass
class _Checks:
    """The checks of one commit, with what hangs off each of them."""

    checks: CommitChecks
    annotations: dict[int, tuple[Annotation, ...]]
    steps: dict[int, tuple[Step, ...]]
    logs: dict[int, str]


def _steps(
    rng: random.Random, job: tuple, started: datetime, outcome: str, seconds: int
) -> list[Step]:
    """The steps of a job that ends as `outcome`: success, failure or in_progress."""
    _workflow, _name, middle, main, after, _span = job
    names = ["Set up job", "Check out the code", middle, main, after]
    lead = [rng.randint(2, 4), rng.randint(1, 5), rng.randint(5, 30)]
    durations = [*lead, max(seconds - sum(lead) - 3, 5), rng.randint(1, 3)]
    steps, clock = [], started
    for number, (name, length) in enumerate(zip(names, durations, strict=True), 1):
        end = clock + timedelta(seconds=length)
        if name == main and outcome == "failure":
            steps.append(Step(number, name, "completed", "failure", clock, end))
        elif name == main and outcome == "in_progress":
            steps.append(Step(number, name, "in_progress", "", clock, None))
        elif name == after and outcome == "failure":
            steps.append(Step(number, name, "completed", "skipped", clock, clock))
            continue
        elif name == after and outcome == "in_progress":
            steps.append(Step(number, name, "queued", "", None, None))
            continue
        else:
            steps.append(Step(number, name, "completed", "success", clock, end))
        clock = end
    return steps


def _log(job: tuple, outcome: str, path: str, line: int, files: int) -> str:
    """A believable end of a job's log, in the words of what ran."""
    workflow = job[0]
    if workflow == "lint":
        head = [
            "Linting Swift files in current working directory",
            f"Linting '{path.rsplit('/', 1)[-1]}' ({files}/{files})",
        ]
        if outcome == "failure":
            return "\n".join(
                [
                    *head,
                    f"{path}:{line}:1: error: Trailing Whitespace Violation: Lines should not have trailing whitespace (trailing_whitespace)",
                    f"Done linting! Found 1 violation, 1 serious in {files} files.",
                    "Error: Process completed with exit code 2.",
                ]
            )
        return "\n".join([*head, f"Done linting! Found 0 violations, 0 serious in {files} files."])
    if workflow == "test":
        head = ["Test Suite 'All tests' started", "Test Case 'SettingsTests/testRows' started."]
        if outcome == "failure":
            return "\n".join(
                [
                    *head,
                    f'{path}:{line}: error: SettingsTests.testRows : XCTAssertEqual failed: ("Status") is not equal to ("Pump status")',
                    "Test Suite 'All tests' failed.",
                    "Executed 41 tests, with 1 failure.",
                    "Error: Process completed with exit code 65.",
                ]
            )
        return "\n".join(
            [*head, "Test Suite 'All tests' passed.", "Executed 41 tests, with 0 failures."]
        )
    action = "Build" if workflow == "build" else "Analysis"
    if outcome == "in_progress":
        return f"{action} started.\nCompiling sources (12/48)"
    return f"{action} started.\nCompiling sources (48/48)\n{action} succeeded."


def _make_run(
    rng: random.Random,
    info: PullInfo,
    sha: str,
    job: tuple,
    outcome: str,
    started: datetime,
    now: datetime,
    anchor_file: tuple[str, int],
    files: int,
) -> tuple[CheckRun, list[Step], str, list[Annotation]]:
    workflow, name, *_rest, span = job
    seconds = rng.randint(*span)
    run_id = stable_number(info.repo, info.number, sha, workflow, name, modulus=10**10) + 7 * 10**9
    workflow_run = stable_number(info.repo, info.number, sha, workflow, modulus=10**10) + 9 * 10**9
    if outcome == "queued":
        steps, status, conclusion, begun, done, tail = [], "queued", "", None, None, None
    elif outcome == "in_progress":
        begun = now - timedelta(minutes=rng.randint(3, 9))
        steps = _steps(rng, job, begun, "in_progress", seconds)
        status, conclusion, done, tail = "in_progress", "", None, outcome
    else:
        begun = started
        steps = _steps(rng, job, begun, outcome, seconds)
        status, conclusion = "completed", outcome
        done, tail = begun + timedelta(seconds=seconds), outcome
    annotations = _annotations(workflow, outcome, *anchor_file)
    run = CheckRun(
        id=run_id,
        name=name,
        workflow=workflow,
        status=status,
        conclusion=conclusion,
        started_at=begun,
        completed_at=done,
        html_url=f"https://github.com/{info.repo}/actions/runs/{workflow_run}/job/{run_id}",
        is_actions=True,
        annotation_count=len(annotations),
    )
    log = _log(job, tail, *anchor_file, files) if tail else ""
    return run, steps, log, annotations


def _annotations(workflow: str, outcome: str, path: str, line: int) -> list[Annotation]:
    if outcome != "failure":
        return []
    if workflow == "lint":
        return [
            Annotation(
                path, line, line, "failure",
                "Lines should not have trailing whitespace (trailing_whitespace)",
                "Trailing Whitespace Violation",
            )
        ]  # fmt: skip
    return [Annotation(".github", 1, 1, "failure", "Process completed with exit code 65.")]


def _commit_checks(
    rng: random.Random,
    info: PullInfo,
    sha: str,
    scenario: str,
    at: datetime,
    now: datetime,
    anchor_file: tuple[str, int],
    files: int,
) -> _Checks:
    empty = _Checks(CommitChecks(sha, (), ()), {}, {}, {})
    if scenario == "none":
        return empty
    jobs = list(JOBS[:3]) + (list(JOBS[3:]) if rng.random() < 0.5 else [])
    outcomes = ["success"] * len(jobs)
    if scenario == "failed":
        outcomes[rng.choice((0, 2))] = "failure"
    elif scenario == "running":
        outcomes[1] = "in_progress"
        if len(jobs) == 4 and rng.random() < 0.5:
            outcomes[3] = "queued"
    runs, annotations, steps, logs = [], {}, {}, {}
    for job, outcome in zip(jobs, outcomes, strict=True):
        started = at + timedelta(minutes=rng.uniform(1, 4))
        run, run_steps, log, notes = _make_run(
            rng, info, sha, job, outcome, started, now, anchor_file, files
        )
        runs.append(run)
        steps[run.id] = tuple(run_steps)
        if log:
            logs[run.id] = log
        if notes:
            annotations[run.id] = tuple(notes)
    statuses = []
    if rng.random() < 0.4:
        statuses.append(
            StatusContext(
                "DCO",
                "success",
                "All commits are signed off",
                f"https://dco-check.example.org/details/{info.repo}/{info.number}",
                at + timedelta(minutes=1),
            )
        )
    if scenario == "running" and rng.random() < 0.3:
        statuses.append(
            StatusContext(
                "docs-preview",
                "pending",
                "Waiting for the preview build",
                f"https://previews.example.org/{info.repo}/{info.number}",
                at + timedelta(minutes=2),
            )
        )
    return _Checks(CommitChecks(sha, tuple(runs), tuple(statuses)), annotations, steps, logs)


# ---------------------------------------------------------------- the whole record


def synthesize_record(info: PullInfo, now: datetime) -> PullRecord:
    rng = random.Random(f"{info.repo}#{info.number}")
    n_files = rng.randint(1, 4)
    n_commits = rng.randint(1, min(3, n_files))
    recipes = [make(rng, info.repo) for make in rng.sample(RECIPES, n_files)]
    owner = [index % n_commits for index in range(n_files)]  # the commit that changes each file

    base_sha = stable_sha(info.repo, info.number, "base")
    commits, times = _commits(rng, info, recipes, owner, base_sha)
    ranges = _ranges(recipes, owner, n_commits)

    anchor_recipe = recipes[0]
    anchor_file = (anchor_recipe.path, anchor_recipe.anchor)
    checks: dict[str, CommitChecks] = {}
    annotations: dict[int, tuple[Annotation, ...]] = {}
    steps: dict[int, tuple[Step, ...]] = {}
    logs: dict[int, str] = {}
    # Its own stream, so that how the checks stand is independent of the rest of the history
    check_rng = random.Random(f"{info.repo}#{info.number}/checks")
    head_roll = check_rng.random()
    for index, commit in enumerate(commits):
        is_head = index == n_commits - 1
        roll = head_roll if is_head else check_rng.random()
        scenario = _pick_scenario(roll, is_head, info.state == "open")
        made = _commit_checks(
            check_rng, info, commit.sha, scenario, times[index], now, anchor_file, n_files
        )
        if made.checks.runs or made.checks.statuses:
            checks[commit.sha] = made.checks
        annotations |= made.annotations
        steps |= made.steps
        logs |= made.logs

    events, threads = _conversation(rng, info, recipes, owner, commits)
    merged_at = closed_at = None
    if info.state == "closed":
        closed_at = info.updated_at
        if info.merged:
            merged_at = closed_at
            events.append(TimelineEvent(MERGED, closed_at, actor="another-example"))
        else:
            events.append(TimelineEvent(CLOSED_EVENT, closed_at, actor="another-example"))
    return assemble(
        info,
        body_html=body_to_html(info.body),
        created_at=commits[0].committed_at + timedelta(minutes=5),
        base_sha=base_sha,
        commits=commits,
        ranges=ranges,
        events=events,
        threads=threads,
        checks=checks,
        annotations=annotations,
        steps=steps,
        logs=logs,
        merged_at=merged_at,
        closed_at=closed_at,
    )


def _commits(
    rng: random.Random,
    info: PullInfo,
    recipes: list[FileRecipe],
    owner: list[int],
    base_sha: str,
) -> tuple[list[Commit], list[datetime]]:
    n_commits = max(owner) + 1
    times = [info.updated_at - timedelta(hours=rng.uniform(1.0, 6.0))]
    for _ in range(n_commits - 1):
        times.insert(0, times[0] - timedelta(hours=rng.uniform(2, 30)))
    commits, parent = [], base_sha
    for index in range(n_commits):
        first = next(r for r, o in zip(recipes, owner, strict=True) if o == index)
        message = first.message
        if rng.random() < 0.35:
            message += "\n\n" + rng.choice(COMMIT_BODIES)
        sha = (
            info.head_sha
            if index == n_commits - 1
            else stable_sha(info.repo, info.number, f"c{index}")
        )
        commits.append(
            Commit(
                sha=sha,
                message=message,
                author_login=info.author_login,
                author_name=author_name(info.author_login),
                authored_at=times[index] - timedelta(minutes=20),
                committed_at=times[index],
                parents=(parent,),
            )
        )
        parent = sha
    return commits, times


def _ranges(recipes: list[FileRecipe], owner: list[int], n_commits: int) -> dict:
    ranges = {}
    for first in range(n_commits):
        for last in range(first, n_commits):
            changes: list[FileChange] = [
                file_change(recipe.path, recipe.status, recipe.patch)
                for recipe, index in zip(recipes, owner, strict=True)
                if first <= index <= last
            ]
            ranges[(first, last)] = file_list(changes)
    return ranges


def _conversation(
    rng: random.Random,
    info: PullInfo,
    recipes: list[FileRecipe],
    owner: list[int],
    commits: list[Commit],
) -> tuple[list[TimelineEvent], list[ReviewThread]]:
    """Sometimes a comment, sometimes a review (with a thread on a line of code)."""
    reviewers = [login for login in PEOPLE if login != info.author_login]

    def when() -> datetime:
        return info.updated_at - timedelta(hours=rng.uniform(0.02, 0.9))

    def url(kind: str, *parts: object) -> str:
        return f"https://github.com/{info.repo}/pull/{info.number}#{kind}-{stable_number(*parts)}"

    events, threads = [], []
    if rng.random() < 0.45:
        at = when()
        events.append(
            TimelineEvent(
                COMMENT,
                at,
                actor=rng.choice(reviewers),
                body_html=body_to_html(rng.choice(COMMENTS)),
                html_url=url("issuecomment", "comment", at.isoformat()),
            )
        )
    if rng.random() < 0.4:
        at = when()
        reviewer = rng.choice(reviewers)
        state = rng.choice(("approved", "approved", "commented", "changes_requested"))
        review_url = url("pullrequestreview", "review", at.isoformat())
        review_id = stable_number("review", info.repo, info.number, at.isoformat())
        thread = None
        if state != "approved" and rng.random() < 0.6:
            index = rng.randrange(len(recipes))
            thread = _thread(
                rng, info, recipes[index], commits[owner[index]], reviewer, at, review_id
            )
            threads.append(thread)
        events.append(
            TimelineEvent(
                REVIEW,
                at,
                actor=reviewer,
                body_html=body_to_html(REVIEW_BODIES[state]),
                html_url=review_url,
                review_state=state,
                review_comments=1 if thread else 0,
            )
        )
    return events, threads


def _thread(
    rng: random.Random,
    info: PullInfo,
    recipe: FileRecipe,
    commit: Commit,
    reviewer: str,
    at: datetime,
    review_id: int,
) -> ReviewThread:
    def link(label: str) -> str:
        number = stable_number(label, info.repo, info.number, at.isoformat())
        return f"https://github.com/{info.repo}/pull/{info.number}#discussion_r{number}"

    comments = [
        ThreadComment(
            reviewer,
            body_to_html(rng.choice(THREAD_COMMENTS)),
            at,
            link("first"),
            review_id,
        )
    ]
    if rng.random() < 0.5:
        comments.append(
            ThreadComment(
                info.author_login,
                body_to_html(rng.choice(THREAD_REPLIES)),
                at + timedelta(minutes=10),
                link("reply"),
                review_id + 1,
            )
        )
    return ReviewThread(
        path=recipe.path,
        line=recipe.anchor,
        original_line=recipe.anchor,
        side="RIGHT",
        resolved=rng.random() < 0.4,
        outdated=False,
        commit_sha=commit.sha,
        comments=tuple(comments),
    )
