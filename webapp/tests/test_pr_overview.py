"""The Overview of a pull request, and every tab's address."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model

from github.fixture_pulls import stamped_log
from github.fixtures import simulate_outage
from github.gateway import (
    COMMENT,
    REVIEW,
    Annotation,
    CheckRun,
    CommitChecks,
    StatusContext,
    Step,
    Timeline,
    TimelineEvent,
)
from github.people import participants
from pulls import rail
from pulls.checks import summarise
from pulls.models import PullRequest, Repository
from pulls.prdata import PullData
from tests.follow_helpers import make_pull, snapshot
from tests.follow_helpers import make_run as saved_run
from tests.pulls_helpers import Spy, body, hand_gateway

HAND = "/pr/jwoglom/TandemKit/9004/"
HAND_REPO = "jwoglom/TandemKit"
HELD = "/pr/nightscout/nocturne/9020/"
EVIL = (
    "<p>Fine text</p><script>alert('body')</script>"
    '<img src="https://evil.example/pixel.png" onerror="alert(1)">'
    '<a href="javascript:alert(2)">click</a>'
    '<img src="https://private-user-images.githubusercontent.com/1/2-a.png?jwt=t" alt="shot">'
)


class Hostile(Spy):
    """The invented GitHub, except that one pull request's description and a comment on it
    carry what a stranger could write."""

    def get_pull_detail(self, full_name, number):
        detail = self.inner.get_pull_detail(full_name, number)
        return replace(detail, body_html=EVIL) if number == 9004 else detail

    def pull_timeline(self, full_name, number):
        found = self.inner.pull_timeline(full_name, number)
        if number != 9004:
            return found
        evil = TimelineEvent(
            COMMENT, found.events[-1].at, actor="sample-contributor", body_html=EVIL
        )
        review = TimelineEvent(
            REVIEW,
            found.events[-1].at,
            actor="another-example",
            review_state="commented",
            body_html=EVIL,
        )
        return Timeline((*found.events, evil, review), found.complete)


@pytest.fixture
def spy(use_gateway):
    return use_gateway(Spy(hand_gateway()))


@pytest.fixture
def hostile(use_gateway):
    return use_gateway(Hostile(hand_gateway()))


def page(client, path, status=200):
    response = client.get(path)
    assert response.status_code == status, path
    return body(response)


def timeline_of(html: str) -> str:
    return html.split('<ol class="tl" id="timeline">')[1].split("</ol>\n      </section>")[0]


# ---------------------------------------------------------------- the description


def test_the_description_is_githubs_rendering_cleaned(local_client, spy):
    html = page(local_client, HAND)
    description = html.split('<article class="post">')[1].split("</article>")[0]
    assert "<strong>example-dev</strong> opened this 6 days ago" in description
    assert "<strong>Last contact</strong> row" in description and "<h3>Testing</h3>" in description
    assert 'target="_blank"' in description and "noopener" in description  # links leave the app


def test_a_script_or_an_event_handler_in_any_body_never_reaches_the_page(local_client, hostile):
    html = page(local_client, HAND)
    for forbidden in ("<script>", "alert(", "onerror", "javascript:", "evil.example"):
        assert forbidden not in html, forbidden
    assert html.count("Fine text") >= 3  # the description, the comment and the review kept it
    assert "<a " in html.split("Fine text")[1]  # the link stayed, without its address


def test_an_image_is_served_by_this_app_not_by_the_host_that_holds_it(local_client, hostile):
    html = page(local_client, HAND)
    assert '<img src="https://' not in html and 'src="http://' not in html
    sources = re.findall(r'<img src="([^"]+)"', html)
    assert sources and all(source.startswith("/media/?u=") for source in sources)


def test_a_description_with_nothing_in_it_says_so(local_client, use_gateway):
    class Empty(Spy):
        def get_pull_detail(self, full_name, number):
            return replace(self.inner.get_pull_detail(full_name, number), body_html="")

    use_gateway(Empty(hand_gateway()))
    html = page(local_client, HAND)
    assert "No description provided." in html


def test_github_down_shows_the_saved_description_as_plain_text_and_a_notice(local_client, spy):
    page(local_client, HAND)  # saves the pull request
    PullRequest.objects.update(body="Saved <b>text</b> & <script>x()</script>")
    local_client.get("/strategies/")
    simulate_outage(True)
    html = page(local_client, HAND)
    assert "GitHub could not be reached just now" in html
    block = html.split('<div class="pre post-pre">')[1].split("</div>")[0]
    assert block == "Saved &lt;b&gt;text&lt;/b&gt; &amp; &lt;script&gt;x()&lt;/script&gt;"
    assert "<script>x()" not in html
    # the page still stands: heading, rail and a note that the conversation is missing
    assert "The conversation could not be read from GitHub just now." in html
    assert "Checks could not be read." in html


def test_github_down_with_no_saved_description_says_there_is_none(local_client, spy):
    page(local_client, HAND)
    PullRequest.objects.update(body="")
    local_client.get("/strategies/")
    simulate_outage(True)
    assert "No description provided." in page(local_client, HAND)


# ---------------------------------------------------------------- the conversation


def test_the_hand_written_conversation_in_order(local_client, spy):
    html = timeline_of(page(local_client, HAND))
    entries = re.findall(r'<li class="(tl-[a-z]+(?: tl-[a-z]+)?)">', html)
    assert entries == [
        "tl-push",  # a17c3d0 and e02d6b1
        "tl-review tl-changes",
        "tl-push",  # 4d2e8f6, the head
        "tl-comment",
        "tl-bot",
        "tl-comment",
        "tl-review tl-approved",
    ]
    first, review, head = re.split(r'(?=<li class="tl-)', html)[1:4]
    assert "pushed 2 commits" in first and "pushed 1 commit" in head
    assert "Add the last-contact row" in first and "Format the time as relative" in first
    assert f'href="{HAND}commits/a17c3d0e5f6b8294c1d3a7e0b9f2c4d68e1a5b37/"' in first
    # an older push has GitHub's rollup, linking to its commit's checks
    assert re.search(
        r'<a class="ci ci-failure" href="[^"]*checks/\?sha=e02d6b1[0-9a-f]+">Failed', first
    )
    assert "requested changes" in review and "2 comments on the code" in review
    assert f'href="{HAND}files/"' in review
    assert "The row says <strong>Never</strong>" in review
    # the head push is tagged and lists its checks, with the counts of the heading's summary
    assert '<span class="tag">head</span>' in head and "head</span>" not in first
    assert "1 failed" in head and "1 running" in head and "4 passed" in head
    assert "lint / SwiftLint" in head and "?check=run-" in head


def test_a_bots_comment_is_folded_and_a_persons_is_not(local_client, spy):
    html = timeline_of(page(local_client, HAND))
    bot = html.split('<li class="tl-bot">')[1].split("</li>")[0]
    assert (
        "<details>" in bot
        and "<summary><strong>github-actions[bot]</strong> Build artifacts" in bot
    )
    assert "<details" not in html.split('<li class="tl-comment">')[1].split("</li>")[0]


def test_the_toggle_and_the_notes_that_belong_to_the_conversation(local_client, spy):
    html = page(local_client, HAND)
    assert 'data-order-for="timeline"' in html and 'id="timeline"' in html
    assert "Older entries are on" not in html and "tl-more" not in html


def test_a_long_conversation_folds_its_earliest_entries(local_client, use_gateway):
    class Long(Spy):
        def pull_timeline(self, full_name, number):
            found = self.inner.pull_timeline(full_name, number)
            extra = tuple(
                TimelineEvent(
                    COMMENT, found.events[0].at, actor=f"person-{i}", body_html="<p>x</p>"
                )
                for i in range(40)
            )
            return Timeline((*extra, *found.events), complete=False)

    use_gateway(Long(hand_gateway()))
    html = page(local_client, HAND)
    assert re.search(r"<summary>Show \d+ earlier</summary>", html)
    assert html.count('<li class="tl-comment">') >= 40  # all still in the page, in the fold
    assert "Older entries are on" in html and "github.com/jwoglom/TandemKit/pull/9004" in html


def test_agentic_runs_are_in_the_conversation_and_the_rail(local_client, spy):
    info = spy.inner.get_pull("jwoglom/TandemKit", 9004)
    pull = make_pull("jwoglom/TandemKit", 9004, head_sha=info.head_sha, title=info.title)
    me = get_user_model().objects.get_or_create(username="example-dev")[0]  # the signed-in user
    done = saved_run(
        me, pull, state="completed", conclusion="success", verdict="works", synced_at=pull.seen_at
    )
    live = saved_run(me, pull, state="completed", conclusion="failure", synced_at=pull.seen_at)
    html = page(local_client, HAND)
    runs = html.split('<li class="tl-run">')
    assert len(runs) == 3
    assert "example-dev</strong> ran the" in runs[1] and f'href="{done.path}"' in runs[1]
    assert "Simulator test" in runs[1]
    sha = pull.head_sha
    assert (
        f' on <a class="sha mono" href="{HAND}commits/{sha}/" title="{sha}">{sha[:7]}</a>'
    ) in runs[1]
    assert "Works as expected" in "".join(runs)
    rail = html.split('<aside class="pr-rail')[1]
    assert f'href="{done.path}"' in rail and f'href="{live.path}"' in rail
    assert snapshot()["label"] in rail


# ---------------------------------------------------------------- the rail


def test_the_overview_rail_starts_with_who_reviewed_or_commented(local_client, spy):
    info = spy.inner.get_pull("jwoglom/TandemKit", 9004)
    rail_html = page(local_client, HAND).split('<aside class="pr-rail')[1]
    card = rail_html.split('id="reviews-title">Reviews</h2>')[1].split("</section>")[0]
    assert rail_html.index("reviews-title") < rail_html.index("checks-title")
    assert '<span class="rv rv-' in card
    took_part = participants(spy.inner.pull_timeline(HAND_REPO, 9004).events, info.author_login)
    assert took_part  # the hand-written conversation has reviewers
    for person in took_part:
        css = {"approved": "approved", "changes_requested": "changes"}.get(
            person.stance, "commented"
        )
        assert f'<li class="who-{css}">' in card and f"</span>{person.login}</li>" in card
    assert f"</span>{info.author_login}</li>" not in card
    assert "more</li>" not in card  # everyone is named here
    # the Agentic tests tab has the same rail, reviews first
    testing = page(local_client, HAND + "testing/")
    assert testing.index('id="reviews-title"') < testing.index('id="checks-title"')


def test_the_rail_says_where_a_failed_check_broke_and_lists_its_errors(local_client, spy):
    rail = page(local_client, HAND).split('<aside class="pr-rail')[1]
    assert "Failed at “Run SwiftLint”</span>" in rail
    assert '<span class="check-took">1m 12s</span>' in rail  # beside the name, never split
    assert "<summary>2 errors</summary>" in rail
    assert (
        '<span class="annot-file">LastContactRow.swift</span><span>:22</span></span> '
        '<span class="annot-msg">Line should be 120'
    ) in rail
    assert '<span class="check-meta">Running</span>' in rail and "4 passed" in rail
    assert "Not tested yet." in rail


LINT_JOB = "https://github.com/jwoglom/TandemKit/actions/runs/82000000001/job/73000000101"


def test_each_error_in_the_rail_links_to_its_line_in_the_job_log(local_client, spy):
    errors = page(local_client, HAND).split('<details class="annots">')[1].split("</details>")[0]
    links = re.findall(r'<a class="annot-link" href="([^"]+)" title="([^"]+)"', errors)
    assert links == [
        # its message is worded otherwise in the log: the step that failed
        (
            f"{LINT_JOB}#step:4",
            "TandemKit/Settings/LastContactRow.swift:22, step 4 “Run SwiftLint” in the job log",
        ),
        # found on line 11 of that step, as GitHub's exit-code annotation (line 13) places it
        (
            f"{LINT_JOB}#step:4:11",
            "TandemKit/Settings/PumpSettingsView.swift:118, line 11 of step 4 “Run SwiftLint” in"
            " the job log",
        ),
    ]
    assert errors.count('target="_blank" rel="noopener noreferrer">') == 2
    # what a screen reader says: the error, and that it opens the log
    assert errors.count('<span class="sr-only"> in the job log</span></a></li>') == 2
    assert errors.count('<span class="annot-go" aria-hidden="true">↗</span>') == 2


def test_workflows_waiting_for_approval_are_the_first_thing_in_the_rail(local_client, spy):
    html = page(local_client, HELD)
    rail = html.split('<aside class="pr-rail')[1]
    assert "2 workflows awaiting approval." in rail
    assert rail.index("awaiting approval") < rail.index("Checks</a>")
    assert 'href="https://github.com/nightscout/nocturne/actions?query=' in rail
    assert "No checks on this commit." in rail


def test_a_failed_check_with_no_step_or_errors_still_says_it_failed(local_client, spy):
    # the status without a job: nothing to read steps or annotations from
    info = spy.inner.get_pull("jwoglom/TandemKit", 9004)
    pr = PullRequest(
        repository=Repository(full_name=info.repo), number=info.number, head_sha=info.head_sha
    )
    checks = CommitChecks("a" * 40, (), (StatusContext("legacy", "failure", "", "", None),))
    built = rail.build(PullData(pr, spy), summarise(checks))
    assert [(row.word, row.errors) for row in built.attention] == [("Failed", ())]
    assert rail.build(PullData(pr, spy), None) is None


def test_only_the_first_five_failures_are_looked_into(local_client, spy):
    info = spy.inner.get_pull("jwoglom/TandemKit", 9004)
    pr = PullRequest(
        repository=Repository(full_name=info.repo), number=info.number, head_sha=info.head_sha
    )
    now = datetime.now(tz=UTC)
    runs = tuple(
        CheckRun(70000 + i, f"job {i}", "ci", "completed", "failure", now, now, "", True, 0)
        for i in range(8)
    )
    spy.reset()
    built = rail.build(PullData(pr, spy), summarise(CommitChecks("a" * 40, runs, ())))
    assert len(built.attention) == 8 and spy.count("job_steps") == rail.LIMIT


# A build that, as Swift on Linux does, writes its errors only to the log: GitHub's one
# annotation is its own "exit code" note. Invented paths.
SWIFT_LOG = [
    "[12/40] Compiling ExampleKit Clock.swift",
    "/__w/ExampleKit/ExampleKit/Sources/ExampleKit/Clock.swift:12:9: error: cannot assign to"
    " property: 'zone' setter is inaccessible",
    " 12 |         schedule.zone = zone",
    "    |                  `- error: cannot assign to property: 'zone' setter is inaccessible",
    "[13/40] Compiling ExampleKit Pump.swift",
    "/__w/ExampleKit/ExampleKit/Sources/ExampleKit/Clock.swift:12:9: error: cannot assign to"
    " property: 'zone' setter is inaccessible",
    "/__w/ExampleKit/ExampleKit/Sources/ExampleKit/Pump/Pump.swift:2172:42: error: value of type"
    " 'Pump' has no member 'reading'",
]
BUILD_JOB = "https://github.com/jwoglom/TandemKit/actions/runs/91000/job/81000"


class FailedBuild(Spy):
    """The invented GitHub, except that every commit's one check is a failed build whose errors
    are only in its log: the log of step 7, from its "Run" line to the runner's exit-code line,
    which GitHub's one annotation places."""

    def __init__(self, inner, log=SWIFT_LOG, exit_line=None):
        super().__init__(inner)
        self.lines = [
            "##[group]Run swift build --build-tests",
            "swift build --build-tests",
            "##[endgroup]",
            *log,
            "##[error]Process completed with exit code 1.",
        ]
        self.exit_line = exit_line or len(self.lines)
        self.now = datetime.now(tz=UTC).replace(microsecond=0)

    def commit_checks(self, full_name, sha):
        run = CheckRun(
            81000, "Linux / plain build + tests", "CI", "completed", "failure",
            self.now - timedelta(seconds=70), self.now, BUILD_JOB, True, 1,
        )  # fmt: skip
        return CommitChecks(sha, (run,), ())

    def check_annotations(self, full_name, check_id):
        line = self.exit_line
        return [Annotation(".github", line, line, "failure", "Process completed with exit code 1.")]

    def job_steps(self, full_name, job_id):
        begun = self.now - timedelta(seconds=40)
        return [
            Step(6, "Cache the build", "completed", "success", begun - timedelta(seconds=5), begun),
            Step(7, "Build, including test targets", "completed", "failure", begun, self.now),
        ]

    def job_log(self, full_name, job_id):
        self.calls.append(("job_log", full_name, job_id))
        return stamped_log("\n".join(self.lines), self.job_steps(full_name, job_id))


def test_errors_only_in_the_log_are_read_from_it_and_githubs_exit_code_note_is_left_out(
    local_client, use_gateway
):
    use_gateway(FailedBuild(hand_gateway()))
    rail = page(local_client, HAND).split('<aside class="pr-rail')[1]
    assert "Failed at “Build, including test targets”</span>" in rail
    assert '<span class="check-took">1m 10s</span>' in rail
    assert "<summary>2 errors</summary>" in rail  # the repeated one counted once
    assert (
        '<span class="mono annot-where"><span class="annot-file">Clock.swift</span>'
        '<span>:12</span></span> <span class="annot-msg">cannot assign to property: &#x27;zone'
        "&#x27; setter is inaccessible</span>"
    ) in rail
    assert (
        '<span class="mono annot-where"><span class="annot-file">Pump.swift</span>'
        '<span>:2172</span></span> <span class="annot-msg">value of type &#x27;Pump&#x27; has no'
        " member &#x27;reading&#x27;</span>"
    ) in rail
    assert "exit code" not in rail and ".github" not in rail
    assert "more on the CI checks tab" not in rail


def test_errors_from_the_log_link_to_the_line_that_first_says_them(local_client, use_gateway):
    use_gateway(FailedBuild(hand_gateway()))
    rail = page(local_client, HAND).split('<aside class="pr-rail')[1]
    links = re.findall(r'<a class="annot-link" href="([^"]+)" title="([^"]+)"', rail)
    assert links == [
        (
            f"{BUILD_JOB}#step:7:5",  # the first of the two lines that say it
            "Sources/ExampleKit/Clock.swift:12, line 5 of step 7 “Build, including test targets”"
            " in the job log",
        ),
        (
            f"{BUILD_JOB}#step:7:10",
            "Sources/ExampleKit/Pump/Pump.swift:2172, line 10 of step 7 “Build, including test"
            " targets” in the job log",
        ),
    ]


def test_an_exit_code_note_that_does_not_fit_the_log_links_to_the_step_only(
    local_client, use_gateway
):
    # it says the exit-code line is line 99 of its step: the step would start above the log's
    # first line, which is all of the log there is, so nothing is placed by it
    gateway = FailedBuild(hand_gateway(), exit_line=99)
    gateway.job_log = lambda full_name, job_id: replace(
        FailedBuild.job_log(gateway, full_name, job_id), cut=False
    )
    use_gateway(gateway)
    rail = page(local_client, HAND).split('<aside class="pr-rail')[1]
    links = re.findall(r'<a class="annot-link" href="([^"]+)"', rail)
    assert links == [f"{BUILD_JOB}#step:7", f"{BUILD_JOB}#step:7"]


def test_a_check_whose_address_is_not_its_job_page_lists_its_errors_without_links(
    local_client, use_gateway
):
    class Elsewhere(FailedBuild):
        def commit_checks(self, full_name, sha):
            checks = super().commit_checks(full_name, sha)
            run = replace(checks.runs[0], html_url=BUILD_JOB.replace("TandemKit", "OtherKit"))
            return replace(checks, runs=(run,))

    use_gateway(Elsewhere(hand_gateway()))
    rail = page(local_client, HAND).split('<aside class="pr-rail')[1]
    assert "<summary>2 errors</summary>" in rail
    assert "annot-link" not in rail and "in the job log" not in rail
    assert 'title="Sources/ExampleKit/Clock.swift:12"><span class="annot-file">' in rail


def test_beyond_three_errors_the_rail_says_how_many_more_are_on_the_checks_tab(
    local_client, use_gateway
):
    log = [
        f"/__w/ExampleKit/ExampleKit/Sources/File{n}.swift:{n}:1: error: problem {n}"
        for n in range(5)
    ]
    use_gateway(FailedBuild(hand_gateway(), log))
    shown = page(local_client, HAND).split('<aside class="pr-rail')[1]
    errors = shown.split('<details class="annots">')[1].split("</details>")[0]
    assert "<summary>5 errors</summary>" in errors
    assert errors.count("<li>") == rail.SHOWN
    assert (
        'File0.swift</span><span>:0</span></span> <span class="annot-msg">problem 0' in errors
        and "problem 3" not in errors
    )
    assert "2 more on the CI checks tab</a>" in errors and "check=" in errors


def test_only_the_first_three_failures_have_their_log_read(local_client, spy):
    info = spy.inner.get_pull("jwoglom/TandemKit", 9004)
    pr = PullRequest(
        repository=Repository(full_name=info.repo), number=info.number, head_sha=info.head_sha
    )
    now = datetime.now(tz=UTC)
    runs = tuple(
        CheckRun(70000 + i, f"job {i}", "ci", "completed", "failure", now, now, "", True, 0)
        for i in range(8)
    )
    spy.reset()
    rail.build(PullData(pr, spy), summarise(CommitChecks("a" * 40, runs, ())))
    assert spy.count("job_log") == rail.LOG_LIMIT


# ---------------------------------------------------------------- old addresses and tabs


def test_a_strategy_or_a_rerun_on_the_overview_goes_to_the_strategys_form(local_client, spy):
    response = local_client.get(HAND + "?project=trio&strategy=trio/simulator&rerun=3")
    assert response.status_code == 302
    assert response["Location"] == (
        HAND + "testing/new/?project=trio&strategy=trio%2Fsimulator&rerun=3"
    )
    assert local_client.get(HAND + "?strategy=x").status_code == 302


TABS = ("", "commits/", "commits/4d2e8f6/", "checks/", "files/", "testing/")


def test_every_tab_answers_for_a_pull_request(local_client, spy):
    for tab in TABS:
        html = page(local_client, HAND + tab)
        assert "Settings screen: show time of last pump contact" in html, tab


def test_every_tab_is_not_found_for_what_is_not_there(local_client, spy):
    for path in (
        "/pr/example-org/sample-chart-lib/1/",  # a repository of no project
        "/pr/nobody/nothing/1/",
        "/pr/jwoglom/TandemKit/424242/",  # no such number
    ):
        for tab in TABS:
            assert local_client.get(path + tab).status_code == 404, path + tab


def test_every_tab_says_it_when_github_cannot_be_reached_and_nothing_is_saved(local_client, spy):
    local_client.get("/strategies/")
    simulate_outage(True)
    for tab in TABS:
        page(local_client, HELD + tab, status=503)


def test_a_tab_only_answers_get_and_head(local_client, spy):
    for tab in TABS[:-1]:
        assert local_client.post(HAND + tab).status_code in (403, 405), tab
