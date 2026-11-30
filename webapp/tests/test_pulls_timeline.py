"""The Overview's conversation: pushes grouped, agentic tests merged in, bots folded."""

from datetime import UTC, datetime, timedelta

from github.gateway import (
    CLOSED,
    COMMENT,
    COMMITTED,
    FORCE_PUSH,
    MERGED,
    READY,
    REVIEW,
    CheckRun,
    CommitChecks,
    Timeline,
    TimelineEvent,
)
from pulls import timeline
from pulls.checks import summarise
from pulls.models import PullRequest, Repository
from runs.models import COMPLETED, IN_PROGRESS, START_FAILED, TestRun

T0 = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
HEAD = "c" * 40
PR = PullRequest(repository=Repository(full_name="example-org/sample-app"), number=7, head_sha=HEAD)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def commit(minutes, sha, actor="example-dev", message="Change\n\nmore", checks="", name=""):
    return TimelineEvent(
        COMMITTED,
        at(minutes),
        actor=actor,
        sha=sha * 40 if len(sha) == 1 else sha,
        message=message,
        author_name=name,
        checks=checks,
    )


def comment(minutes, actor="another-example", body="<p>Hello</p>", bot=False):
    return TimelineEvent(COMMENT, at(minutes), actor=actor, body_html=body, actor_is_bot=bot)


def run(minutes, state=COMPLETED, login="sample-contributor", label="Simulator test"):
    return TestRun(
        created_at=at(minutes),
        requested_login=login,
        state=state,
        strategy_key="s",
        strategy_snapshot={"label": label},
        head_sha_at_request="a" * 40,
    )


def build(events, runs=(), head=None, **kwargs):
    return timeline.build(Timeline(tuple(events)), PR, list(runs), head, **kwargs)


def kinds(conversation):
    return [item.kind for item in (*conversation.folded, *conversation.shown)]


def test_commits_in_a_row_by_one_person_are_one_push():
    pushes = build([commit(0, "a"), commit(5, "b"), commit(9, "c")]).shown
    assert len(pushes) == 1 and pushes[0].kind == "push"
    push = pushes[0]
    assert push.count == 3 and push.actor == "example-dev"
    assert [c.title for c in push.commits] == ["Change"] * 3  # the first line of the message
    assert push.commits[0].sha == "a" * 40  # in full: the page links it by the full sha
    assert push.at == at(9)  # when the last one arrived


def test_another_person_or_anything_between_starts_a_new_push():
    conversation = build(
        [
            commit(0, "a"),
            commit(1, "b", actor="another-example"),
            commit(2, "d", actor="another-example"),
            comment(3),
            commit(4, "e", actor="another-example"),
        ]
    )
    assert kinds(conversation) == ["push", "push", "comment", "push"]
    counts = [item.count for item in conversation.shown if item.kind == "push"]
    assert counts == [1, 2, 1]


def test_a_commit_with_no_account_is_by_its_authors_name():
    conversation = build(
        [
            commit(0, "a", actor="", name="Pat Example"),
            commit(1, "b", actor="", name="Pat Example"),
            commit(2, "c", actor="", name="Someone Else"),
        ]
    )
    pushes = conversation.shown
    assert [(p.actor, p.count) for p in pushes] == [("Pat Example", 2), ("Someone Else", 1)]


def test_the_head_push_is_marked_and_shows_the_heads_checks_in_full():
    checks = CommitChecks(
        HEAD,
        runs=(
            CheckRun(1, "lint", "ci", "completed", "failure", T0, T0, "", True, 0),
            CheckRun(2, "unit", "ci", "completed", "success", T0, T0, "", True, 0),
        ),
        statuses=(),
    )
    summary = summarise(checks)
    conversation = build(
        [
            commit(0, "a", checks="failure"),
            commit(30, HEAD, actor="another-example", checks="failure"),
        ],
        head=summary,
    )
    old, new = conversation.shown
    assert not old.is_head and new.is_head
    assert new.summary is summary and (new.glyph, new.word) == ("failure", "1 failed")
    # an older push has only GitHub's rollup, linking to the Checks tab at that commit
    assert old.summary is None
    assert (old.glyph, old.word) == ("failure", "Failed")
    assert old.checks_url == f"/pr/example-org/sample-app/7/checks/?sha={'a' * 40}"


def test_the_rollup_words_and_a_commit_without_checks():
    def push(rollup):
        return build([commit(0, "a", checks=rollup)]).shown[0]

    assert (push("success").glyph, push("success").word) == ("success", "Passed")
    assert (push("pending").glyph, push("pending").word) == ("running", "Running")
    assert (push("").glyph, push("").word) == ("", "")


def test_a_head_push_whose_checks_could_not_be_read_falls_back_to_the_rollup():
    push = build([commit(0, HEAD, checks="success")], head=None).shown[0]
    assert push.is_head and push.summary is None and push.word == "Passed"


def test_a_force_push_names_both_commits_in_full():
    event = TimelineEvent(FORCE_PUSH, at(1), actor="example-dev", sha="d" * 40, before_sha="e" * 40)
    item = build([event]).shown[0]
    assert (item.kind, item.actor, item.before, item.after) == (
        "force",
        "example-dev",
        "e" * 40,
        "d" * 40,
    )


def test_reviews_say_what_they_decided_and_count_their_comments_on_the_code():
    def review(state, body="", comments=0):
        event = TimelineEvent(
            REVIEW,
            at(1),
            actor="another-example",
            review_state=state,
            body_html=body,
            review_comments=comments,
        )
        return build([event]).shown[0]

    assert review("approved").verb == "approved" and review("approved").tone == "tl-approved"
    assert review("changes_requested").verb == "requested changes"
    assert review("changes_requested").tone == "tl-changes"
    assert review("commented").verb == "commented"
    assert "dismissed" in review("dismissed").verb
    carried = review("changes_requested", "<p>See below</p>", 2)
    assert carried.comments == 2 and "See below" in carried.body
    assert review("approved").body == ""


def test_bodies_are_cleaned_before_anything_else():
    evil = (
        "<p>ok</p><script>alert(1)</script>"
        '<img src="x" onerror="alert(2)"><a href="javascript:x">l</a>'
    )
    item = build([comment(1, body=evil)]).shown[0]
    assert "<script" not in item.body and "onerror" not in item.body
    assert "javascript:" not in item.body and "<p>ok</p>" in item.body
    review = TimelineEvent(REVIEW, at(1), actor="a", review_state="commented", body_html=evil)
    assert "<script" not in build([review]).shown[0].body


def test_a_bots_comment_is_folded_under_its_first_line():
    body = "<p><strong>Build artifacts for <code>4d2e8f6</code> are ready</strong></p><p>More.</p>"
    item = build([comment(1, actor="ci-bot[bot]", body=body, bot=True)]).shown[0]
    assert item.is_bot and item.summary == "Build artifacts for 4d2e8f6 are ready"
    person = build([comment(1, body=body)]).shown[0]
    assert not person.is_bot and person.summary == ""


def test_a_long_first_line_is_cut():
    line = timeline.first_line("<p>" + "word " * 100 + "</p>")
    assert len(line) <= timeline.SUMMARY_LENGTH and line.endswith("…")
    assert timeline.first_line("") == "" and timeline.first_line("<p>  </p>") == ""


def test_merged_closed_and_ready_are_one_liners():
    events = [
        TimelineEvent(READY, at(1), actor="example-dev"),
        TimelineEvent(CLOSED, at(2), actor="another-example"),
        TimelineEvent(MERGED, at(3), actor="another-example"),
    ]
    items = build(events).shown
    assert [(i.kind, i.verb) for i in items] == [
        ("state", "marked this ready for review"),
        ("state", "closed this"),
        ("state", "merged this"),
    ]


def test_agentic_runs_are_merged_in_by_time():
    conversation = build(
        [comment(10), comment(30)],
        runs=[run(20), run(40, state=IN_PROGRESS), run(0, state=START_FAILED)],
    )
    assert kinds(conversation) == ["run", "comment", "run", "comment", "run"]
    verbs = [i.verb for i in conversation.shown if i.kind == "run"]
    assert verbs == ["tried to start", "ran", "started"]
    first = next(i for i in conversation.shown if i.kind == "run")
    assert first.run.label == "Simulator test"


def test_the_order_is_oldest_first_whatever_order_things_arrive_in():
    conversation = build([comment(30, actor="c"), comment(10, actor="a"), comment(20, actor="b")])
    assert [i.actor for i in conversation.shown] == ["a", "b", "c"]


def test_runs_alone_make_a_conversation_when_github_cannot_be_read():
    conversation = timeline.build(None, PR, [run(1)], None)
    assert (conversation.read, conversation.complete) == (False, True)
    assert kinds(conversation) == ["run"]


def test_an_incomplete_timeline_says_so():
    conversation = timeline.build(Timeline((comment(1),), complete=False), PR, [], None)
    assert conversation.read and not conversation.complete


def test_the_earliest_entries_are_folded_when_there_are_many():
    events = [comment(i, actor=f"person-{i:02d}") for i in range(35)]
    conversation = build(events)
    assert len(conversation.folded) == 5 and len(conversation.shown) == 30
    assert conversation.folded[0].actor == "person-00"
    assert conversation.shown[0].actor == "person-05"
    assert conversation.count == 35
    few = build(events[:30])
    assert few.folded == () and len(few.shown) == 30


def test_the_fold_point_can_be_chosen():
    conversation = build([comment(i) for i in range(6)], fold_after=2)
    assert (len(conversation.folded), len(conversation.shown)) == (4, 2)
