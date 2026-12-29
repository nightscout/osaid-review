"""The Reviews cell of a list row and the Reviews card of a pull request page."""

from datetime import UTC, datetime, timedelta

from github.gateway import COMMENT, REVIEW, Participant, Timeline, TimelineEvent
from github.people import participants
from pulls import reviews
from pulls.models import PullRequest, Repository

HEAD = "a" * 40
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def at(hours):
    return T0 + timedelta(hours=hours)


def pull(**fields):
    """A pull request by example-dev (invented), not saved."""
    return PullRequest(repository=Repository(full_name="example-org/app"), number=1, head_sha=HEAD,
                       author_login="example-dev", **fields)  # fmt: skip


def current(**fields):
    return pull(facts_sha=HEAD, facts_at=T0, **fields)


CONVERSATION = Timeline(
    (
        TimelineEvent(COMMENT, at(1), actor="third-example"),
        TimelineEvent(COMMENT, at(2), actor="example-dev"),  # the author
        TimelineEvent(COMMENT, at(3), actor="a-bot", actor_is_bot=True),
        TimelineEvent(REVIEW, at(4), actor="another-example", review_state="commented"),
        TimelineEvent(REVIEW, at(5), actor="sample-contributor", review_state="changes_requested"),
        TimelineEvent(REVIEW, at(6), actor="another-example", review_state="approved"),
        TimelineEvent(REVIEW, at(7), actor="fourth-example", review_state="approved"),
        TimelineEvent(REVIEW, at(8), actor="fourth-example", review_state="dismissed"),
    )
)


def test_who_took_part_those_with_a_say_first_each_in_the_order_they_first_took_part():
    assert participants(CONVERSATION.events, "Example-Dev") == (
        Participant("another-example", "approved"),
        Participant("sample-contributor", "changes_requested"),
        Participant("third-example", "commented"),
        Participant("fourth-example", "commented"),  # their approval was dismissed
    )


def test_the_page_names_everyone_from_its_conversation_with_githubs_decision():
    found = reviews.for_page(current(review_decision="review_required"), CONVERSATION)
    assert (found.decision, found.css) == ("Review required", "requested")
    assert [(p.login, p.css) for p in found.people] == [
        ("another-example", "approved"),
        ("sample-contributor", "changes"),
        ("third-example", "commented"),
        ("fourth-example", "commented"),
    ]
    assert [group.more for group in found.groups] == [0]  # all four, uncapped
    assert [p.word for p in found.people[:2]] == ["approved", "asked for changes"]


def test_with_facts_about_an_older_head_the_decision_comes_from_the_reviews():
    stale = pull(facts_sha="b" * 40, facts_at=T0, review_decision="approved")
    assert reviews.for_page(stale, CONVERSATION).decision == "Changes requested"
    only_comments = Timeline((TimelineEvent(COMMENT, at(1), actor="third-example"),))
    assert reviews.for_page(stale, only_comments).decision == "No review"
    approved = Timeline((TimelineEvent(REVIEW, at(1), actor="x-example", review_state="approved"),))
    assert reviews.for_page(stale, approved).decision == "Approved"


def test_without_the_conversation_the_page_falls_back_to_the_saved_people():
    saved = current(review_decision="approved", people=[["another-example", "approved"]])
    found = reviews.for_page(saved, None)
    assert (found.decision, [p.login for p in found.people]) == ("Approved", ["another-example"])


def test_a_row_names_three_of_each_and_counts_the_rest_and_says_nothing_about_an_older_head():
    many = [
        *([f"ok-{n}", "approved"] for n in range(3)),
        *([f"no-{n}", "changes_requested"] for n in range(2)),
        *([f"person-{n}", "commented"] for n in range(7)),
    ]
    found = reviews.for_row(current(review_decision="", people=many))
    assert (found.decision, found.css) == ("No review", "none")
    reviewers, commenters = found.groups
    # changes asked for before approvals
    assert [p.login for p in reviewers.people] == ["no-0", "no-1", "ok-0"]
    assert reviewers.hidden == ("ok-1", "ok-2")
    assert [p.login for p in commenters.people] == [f"person-{n}" for n in range(3)]
    assert commenters.more == 4
    assert reviews.for_row(pull(facts_sha="b" * 40, facts_at=T0, people=many)) is None
    odd = current(
        people=[["ok-example", "commented"], ["bad", "shrugged"], "junk", [3, "approved"]]
    )
    assert [p.login for p in reviews.for_row(odd).people] == ["ok-example"]
