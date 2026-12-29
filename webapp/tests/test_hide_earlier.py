"""Once the bot posts a comment, it hides its earlier ones of the same kind as outdated."""

import pytest

from github import commenter
from runs import comment
from runs.models import AuditEvent
from runs.start import audit

REPO = "nightscout/Trio"


def url(n):
    return f"https://github.com/{REPO}/pull/1#issuecomment-{n}"


class FakeApp:
    def __init__(self, missing=(), errors=None):
        self.missing, self.errors, self.hidden = missing, errors, []

    def token_for_repo(self, repo):
        return "ghs_installation"

    def _send(self, method, path, token, *, json=None, raise_on_trouble=True):
        number = int(path.rsplit("/", 1)[1]) if method == "GET" else 0
        if method == "POST":
            self.hidden.append(json["variables"]["id"])
        status = 404 if number in self.missing else 200
        answer = {"node_id": f"IC_{number}"} if method == "GET" else {"errors": self.errors}

        class Response:
            status_code = status

            @staticmethod
            def json():
                return answer

        return Response()


@pytest.fixture
def bot(monkeypatch, settings):
    settings.LOCAL_MODE = None
    app = FakeApp()
    monkeypatch.setattr(commenter, "bot_app", lambda: app)
    return app


def said(detail, strategy="sim", action=AuditEvent.RUN_COMMENT, number=1):
    audit(
        action,
        "someone",
        project_key="trio",
        strategy_key=strategy,
        repo=REPO,
        number=number,
        detail=detail,
    )


@pytest.mark.django_db
def test_only_older_comments_of_the_same_kind_on_the_pull_request_are_hidden(bot):
    said(url(10))
    said(commenter.REFUSED)
    said(url(11), strategy="phone")
    said(url(12), action=AuditEvent.REVIEW_COMMENT)
    said(url(13), number=2)
    said(url(20))  # the new one
    said(url(30))  # posted after it
    comment.hide_earlier(
        REPO, 1, url(20), action=AuditEvent.RUN_COMMENT, project_key="trio", strategy_key="sim"
    )
    assert bot.hidden == ["IC_10"]


def test_a_deleted_comment_is_passed_over_and_a_refusal_raises_nothing(bot):
    bot.missing, bot.errors = (10,), [{"type": "FORBIDDEN"}]
    commenter.hide_earlier(REPO, url(20), [url(10), url(11), url(12)])
    assert bot.hidden == ["IC_11", "IC_12"]


def test_nothing_is_hidden_when_nothing_was_posted(bot):
    commenter.hide_earlier(REPO, "", [url(10)])
    assert bot.hidden == []
