"""Posting a finished run's comment on its pull request as the bot App (runs/comment.py,
github/commenter.py), and the config that allows it (registry)."""

from dataclasses import replace

import pytest
from django.core.exceptions import ImproperlyConfigured

from github import commenter
from publicruns import layout
from registry import get_registry
from registry.loader import load_text
from registry.model import RunCommentSettings
from runs import comment
from runs.models import AuditEvent, TestRun
from tests.follow_helpers import make_pull, make_run
from tests.pulls_helpers import body

# Invented text, standing in for what a testing agent writes
COMMENT = (
    "### Test run\n\nWorks, cc @maintainer.\n\n"
    "| ![Row: shown](https://github.com/user-attachments/assets/a.png)<br><sub>Row: shown</sub> |"
)
PAGE = "https://review.example/runs/1"


class FakeApp:
    def __init__(self, status=201, issued="ghs_installation"):
        self.status, self.token, self.sent = status, issued, []

    def token_for_repo(self, repo):
        return self.token

    def installation_for_repo(self, repo):
        return 1 if self.token else None

    def _send(self, method, path, token, *, json=None, raise_on_trouble=True):
        self.sent.append((method, path, token, json))

        class Response:
            status_code = self.status

            @staticmethod
            def json():
                return {"html_url": "https://github.com/nightscout/Trio/pull/9001#issuecomment-1"}

        return Response()


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


@pytest.fixture
def bot(monkeypatch, settings):
    settings.LOCAL_MODE = None
    app = FakeApp()
    monkeypatch.setattr(commenter, "bot_app", lambda: app)
    return app


def finished(user, **kwargs) -> TestRun:
    values = {
        "state": "completed",
        "conclusion": "success",
        "results_state": "stored",
        "verdict": "works",
        "comment": COMMENT,
        **kwargs,
    }
    return make_run(user, **values)


def press(client, run):
    return client.post(f"/runs/{run.pk}/comment/")


# ---------------------------------------------------------------- the registry


def test_the_shipped_config_names_one_bot_that_no_strategy_can_use():
    registry = get_registry()
    assert registry.comment_connection.name == "osaid-review-bot"
    assert not registry.comment_connection.default
    used = {r.connection for p in registry.projects for s in p.strategies for r in s.runners}
    assert used and "osaid-review-bot" not in used
    trio = registry.project("trio")
    assert trio.run_comments == RunCommentSettings(post=True, inline_images=("*",))


BASE = """
[connections.main]
default = true
{bot}
[projects.p]
name = "P"
access = []
root = "example/app"
base_branch = "main"
discover = "none"
{extra}
"""


def _load(bot="", extra=""):
    return load_text(BASE.format(bot=bot, extra=extra), "test")


def test_without_a_bot_or_a_run_comments_table_nothing_is_posted():
    registry = _load()
    assert registry.comment_connection is None
    assert registry.project("p").run_comments == RunCommentSettings()


@pytest.mark.parametrize(
    ("bot", "extra", "problem"),
    [
        ("[connections.bot]\ncomments = true\ndefault = true\n", "", "default"),
        (
            "[connections.bot]\ncomments = true\n[connections.bot2]\ncomments = true\n",
            "",
            "comments",
        ),
        ("", "[projects.p.run_comments]\npost = true\nother = 1\n", "other"),
        ("", '[projects.p.run_comments]\npost = "yes"\n', "post"),
        ("", '[projects.p.run_comments]\ninline_images = ["not an owner!"]\n', "inline_images"),
    ],
)
def test_a_bad_bot_or_run_comments_table_is_refused(bot, extra, problem):
    with pytest.raises(ImproperlyConfigured, match=problem):
        _load(bot, extra)


def test_inline_image_owners_are_read_in_lower_case():
    registry = _load(
        "[connections.bot]\ncomments = true\n",
        '[projects.p.run_comments]\npost = true\ninline_images = ["JWoglom"]\n',
    )
    assert registry.comment_connection.name == "bot"
    assert registry.project("p").run_comments.inline_images == ("jwoglom",)


# ---------------------------------------------------------------- the commenter


@pytest.mark.parametrize(
    ("app", "error"),
    [
        (None, commenter.NO_BOT),
        (FakeApp(issued=None), commenter.NOT_INSTALLED),
        (FakeApp(status=403), commenter.REFUSED),
        (FakeApp(status=404), commenter.REFUSED),
        (FakeApp(status=422), "GitHub answered 422 to the comment."),
    ],
)
def test_the_commenter_says_why_it_could_not_post(app, error, monkeypatch, settings):
    settings.LOCAL_MODE = None
    monkeypatch.setattr(commenter, "bot_app", lambda: app)
    assert commenter.post("nightscout/Trio", 9001, "text") == commenter.Posted(error=error)


def test_the_commenter_never_posts_in_local_mode(bot, settings):
    settings.LOCAL_MODE = "offline"
    assert commenter.post("nightscout/Trio", 9001, "x").error == commenter.NOT_HERE
    assert bot.sent == []


def test_the_commenter_posts_once_to_the_issue_comments_and_caps_the_text(bot):
    posted = commenter.post("nightscout/Trio", 9001, "x" * 70_000)
    assert posted.url.endswith("#issuecomment-1") and posted.error == ""
    ((method, path, token, sent),) = bot.sent
    assert (method, path, token) == (
        "POST",
        "/repos/nightscout/Trio/issues/9001/comments",
        "ghs_installation",
    )
    assert len(sent["body"]) == commenter.BODY_MAX


def test_a_missing_bot_key_is_no_bot(settings, monkeypatch):
    from github import apps

    def unconfigured(name):
        raise ImproperlyConfigured("no key")

    monkeypatch.setattr(apps, "app_for", unconfigured)
    assert commenter.bot_app() is None


# ---------------------------------------------------------------- the text


@pytest.mark.django_db
def test_elsewhere_the_screenshots_are_left_out_and_mentions_ping_nobody(me, use_registry):
    registry = get_registry()
    listed = RunCommentSettings(post=True, inline_images=("jwoglom",))
    use_registry(
        replace(
            registry,
            projects=tuple(replace(p, run_comments=listed) for p in registry.projects),
        )
    )
    run = finished(me)
    text = comment.body(run, PAGE)
    assert "user-attachments" not in text and "<sub>Row: shown</sub>" in text
    assert "The screenshots are left out here" in text and PAGE in text
    assert "@maintainer" not in text and "@​maintainer" in text
    assert f"An automated test of {run.head_sha_at_request}, not an approval." in text
    assert text.startswith(f"<!-- osaid-review-status-update-comment:{run.run_uuid} -->\n")


@pytest.mark.django_db
def test_on_a_listed_owners_pull_request_the_screenshots_stay(me):
    run = finished(me, pull=make_pull(repo="jwoglom/TandemKit", number=9004))
    text = comment.body(run, PAGE)
    assert "user-attachments/assets/a.png" in text and "left out here" not in text


@pytest.mark.django_db
def test_where_every_account_is_listed_only_a_screenshot_never_uploaded_is_left_out(me):
    text = comment.body(finished(me), PAGE)
    assert "user-attachments/assets/a.png" in text and "left out here" not in text
    local = finished(me, comment="| ![Row](./screenshots/1.png)<br><sub>Row</sub> |")
    text = comment.body(local, PAGE)
    assert "./screenshots/1.png" not in text and "<sub>Row</sub>" in text


@pytest.mark.django_db
def test_a_long_comment_is_cut_with_a_link_to_the_whole(me):
    run = finished(me, comment="word " * 20_000)
    text = comment.body(run, PAGE)
    assert len(text) <= layout.BODY_MAX and "The comment is cut here" in text


# ---------------------------------------------------------------- the button


@pytest.mark.django_db
def test_the_button_posts_once_as_the_bot_and_the_page_links_the_comment(client, me, bot):
    run = finished(me)
    response = press(client, run)
    assert response.status_code == 302 and response["Location"].endswith(f"{run.path}#comment")
    run.refresh_from_db()
    assert run.comment_url.endswith("#issuecomment-1") and run.comment_login == "someone"
    ((_, path, _, sent),) = bot.sent
    assert path == "/repos/nightscout/Trio/issues/9001/comments"
    assert run.public_path in sent["body"]
    event = AuditEvent.objects.get(action=AuditEvent.RUN_COMMENT)
    assert event.login == "someone" and event.detail == run.comment_url
    html = body(client.get(run.path))
    assert "Open the comment ↗" in html and "Post on the pull request</button>" not in html
    # a second press posts nothing
    assert press(client, run).status_code == 409
    assert len(bot.sent) == 1


@pytest.mark.django_db
def test_a_refused_post_is_said_on_the_page_and_can_be_tried_again(client, me, monkeypatch):
    from django.conf import settings

    settings.LOCAL_MODE = None
    monkeypatch.setattr(commenter, "bot_app", lambda: FakeApp(status=403))
    run = finished(me)
    response = press(client, run)
    assert response.status_code == 502
    assert commenter.REFUSED in body(response)
    run.refresh_from_db()
    assert run.comment_url == "" and run.comment_error == commenter.REFUSED
    good = FakeApp()
    monkeypatch.setattr(commenter, "bot_app", lambda: good)
    assert press(client, run).status_code == 302 and len(good.sent) == 1


@pytest.mark.django_db
def test_someone_who_lost_access_is_refused_and_audited(client, me, bot, gateway):
    run = finished(me)
    body(client.get(run.path))  # the session knows the access
    gateway.identities["someone"].teams.clear()
    response = press(client, run)
    assert response.status_code == 403 and bot.sent == []
    assert AuditEvent.objects.get(action=AuditEvent.RUN_COMMENT_REFUSED).detail == comment.NO_ACCESS


@pytest.mark.django_db
def test_when_github_cannot_say_who_may_post_nothing_is_posted(client, me, bot, monkeypatch):
    from github import GitHubUnavailable

    def down(request, project_key):
        raise GitHubUnavailable("simulated")

    run = finished(me)
    body(client.get(run.path))  # the session knows the access
    monkeypatch.setattr(comment, "decide_now", down)
    response = press(client, run)
    assert response.status_code == 403 and bot.sent == []
    assert (
        AuditEvent.objects.get(action=AuditEvent.RUN_COMMENT_REFUSED).detail == comment.UNCONFIRMED
    )


@pytest.mark.django_db
def test_when_only_a_new_sign_in_can_say_nothing_is_posted(client, me, bot, monkeypatch):
    from accounts.access import SignInAgain

    def expired(request, project_key):
        raise SignInAgain(project_key)

    run = finished(me)
    monkeypatch.setattr(comment, "decide_now", expired)
    response = press(client, run)
    assert response.status_code == 403 and bot.sent == []
    assert comment.SIGN_IN in body(response)
    assert 'action="/accounts/github/login/"' in body(response)
    assert AuditEvent.objects.get(action=AuditEvent.RUN_COMMENT_REFUSED).detail == comment.SIGN_IN


@pytest.mark.django_db
def test_no_button_where_the_project_does_not_allow_it(client, me, bot, use_registry):
    registry = get_registry()
    use_registry(
        replace(
            registry,
            projects=tuple(
                replace(p, run_comments=RunCommentSettings()) for p in registry.projects
            ),
        )
    )
    run = finished(me)
    html = body(client.get(run.path))
    assert "Post on the pull request</button>" not in html
    assert "Nothing is posted to GitHub by this tool." in html
    assert press(client, run).status_code == 403 and bot.sent == []


@pytest.mark.django_db
def test_no_button_for_a_run_without_a_comment_or_one_that_failed(client, me, bot):
    for run in (finished(me, comment=""), finished(me, conclusion="failure")):
        assert "Post on the pull request</button>" not in body(client.get(run.path))
        assert press(client, run).status_code == 409
    assert bot.sent == []


@pytest.mark.django_db
def test_posting_needs_a_post_request(client, me, bot):
    run = finished(me)
    assert client.get(f"/runs/{run.pk}/comment/").status_code == 405
    assert bot.sent == []
