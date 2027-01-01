"""The public page of a run (publicruns.views) and the comment the bot posts when a run ends, which
links it (publicruns.autocomment, publicruns.layout). GitHub is a stand-in throughout:
nothing is posted anywhere."""

import re
from dataclasses import replace
from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.utils import timezone

from github import GitHubUnavailable, commenter
from publicruns import autocomment, layout
from registry import get_registry
from registry.model import StatusCommentSettings
from reviews import comment as review_comment
from reviews import offer
from reviews.models import AgenticReview
from runs import background, sync
from runs.models import VERDICT_LABELS, AuditEvent, TestRun
from tests.autofill_helpers import person
from tests.follow_helpers import SHA, make_pull, make_run, scripted
from tests.pulls_helpers import body
from tests.runs_helpers import DEPLOYED

pytestmark = pytest.mark.django_db

COMMENT = "https://github.com/nightscout/Trio/pull/9001#issuecomment-77"
ZWSP = "\u200b"
PARTLY = VERDICT_LABELS["partial"][0]
LOG = "https://github.com/example-org/harness/actions/runs/1"
RECORD = {
    "tier": "high",
    "reviewer": "osaid-review agentic review (m, fresh context)",
    "summary": "Changes the override list.",
    "human_review": {"status": "pending"},
    "checks": [{"name": "Secrets (trufflehog)", "result": "pass", "detail": "nothing found"}],
    "findings": [{"label": "nit", "summary": "A typo.", "file": "Sources/a.swift", "line": 3}],
    "files": [{"path": "Sources/a.swift", "tier": "high", "tier_reason": "dosing"}],
}


class FakeApp:
    """The bot App: remembers what it was asked to write, and answers as the test says."""

    def __init__(self):
        self.status, self.token, self.error, self.sent = 201, "ghs_installation", None, []
        self.headers = {}

    def token_for_repo(self, repo):
        return self.token

    def installation_for_repo(self, repo):
        return 1

    def _send(self, method, path, token, *, json=None, raise_on_trouble=True):
        if self.error:
            raise self.error
        self.sent.append((method, path, json["body"]))

        class Response:
            status_code = self.status
            headers = self.headers

            @staticmethod
            def json():
                return {"html_url": COMMENT}

        return Response()


@pytest.fixture
def bot(monkeypatch, settings, gateway):
    settings.LOCAL_MODE = None
    app = FakeApp()
    monkeypatch.setattr(commenter, "bot_app", lambda: app)
    return app


@pytest.fixture
def me(django_user_model):
    return django_user_model.objects.create(username="someone")


@pytest.fixture
def pair():
    with scripted() as pair:
        yield pair


@pytest.fixture
def set_comments(use_registry):
    def set_to(**kwargs):
        registry = get_registry()
        settings = StatusCommentSettings(**kwargs)
        projects = tuple(replace(p, status_comments=settings) for p in registry.projects)
        use_registry(replace(registry, projects=projects))

    return set_to


def finished(user, **kwargs) -> TestRun:
    values = {
        "state": "completed",
        "conclusion": "success",
        "results_state": "stored",
        "verdict": "works",
        "summary": "The override's name shows.",
        "comment": "Posted only when someone asks.",
        "instructions": "Rename an override.",
        "options": [{"label": "Pump", "value_label": "Pump Simulator"}],
        "steps": [{"name": "Build", "state": "completed", "conclusion": "success", "seconds": 4}],
        "external_url": LOG,
        "completed_at": timezone.now(),
        **kwargs,
    }
    return make_run(user, **values)


def make_review(**kwargs) -> AgenticReview:
    pull = make_pull()
    values = {
        "pull": pull,
        "repo": pull.repo,
        "number": pull.number,
        "head_sha": SHA,
        "project_key": "trio",
        "requested_by": person(),
        "requested_login": "example-dev",
        "status": "succeeded",
        "record": RECORD,
        "finished_at": timezone.now(),
        **kwargs,
    }
    return AgenticReview.objects.create(**values)


# ---------------------------------------------------------------- the page


def test_anyone_with_the_address_reads_the_run_and_only_the_run(client, gateway, me, set_comments):
    set_comments(report=False)
    run = finished(me)
    assert re.fullmatch("[0-9a-f]{64}", run.run_uuid)
    response = client.get(run.public_path)
    assert response.status_code == 200
    page = body(response)
    for shown in (
        "Trio Simulator test of nightscout/Trio",
        "Works as expected",
        "The override&#x27;s name shows.",
        "started by someone",
        "Rename an override.",
        "Pump Simulator",
        "Build",
        "not an approval, a release or medical advice",
    ):
        assert shown in page, shown
    # nothing of the app around it, nothing to press, and no way in
    for absent in ("<nav", "<header", "<form", "<button", "<script", "Sign", 'href="/runs'):
        assert absent not in page, absent
    # nor what only the test's private repository holds
    for absent in ("Posted only when someone asks.", LOG, "<iframe"):
        assert absent not in page, absent


def test_the_page_is_kept_out_of_searches_caches_and_referrers(client, gateway, me):
    response = client.get(finished(me).public_path)
    assert "noindex" in response["X-Robots-Tag"]
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert not response.cookies
    assert 'name="robots" content="noindex' in body(response)


def test_each_kind_of_run_has_its_own_address(client, gateway, me):
    run, review = finished(me), make_review()
    assert run.public_path == f"/public/runs/{run.run_uuid}"
    assert review.public_path == f"/public/reviews/{review.run_uuid}"
    assert client.get(f"/public/reviews/{run.run_uuid}").status_code == 404
    assert client.get(f"/public/runs/{review.run_uuid}").status_code == 404


def test_an_unknown_address_is_not_found(client, gateway, me):
    run = finished(me)
    for path in ("0" * 64, str(run.pk), run.run_uuid[:-1], run.run_uuid.upper() + "0"):
        assert client.get(f"/public/runs/{path}").status_code == 404, path


def test_the_page_only_reads(client, gateway, me, pair):
    driver, _ = pair
    run = make_run(me, state="queued")
    page = body(client.get(run.public_path))
    assert driver.calls == []  # a stranger cannot make the app ask GitHub
    assert "Waiting for a free machine" in page and 'http-equiv="refresh"' in page
    assert client.post(run.public_path).status_code == 405


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"conclusion": "failure"}, "The run failed. There is no verdict."),
        ({"conclusion": "cancelled", "cancelled_by_login": "someone"}, "Cancelled by someone."),
        ({"results_state": "pending", "verdict": ""}, "has not been collected yet"),
        ({"results_state": "missing", "verdict": ""}, "could not be read"),
        ({"state": "start_failed", "failure_reason": "o/secret said no"}, "could not start"),
    ],
)
def test_a_run_without_a_result_says_so(client, gateway, me, fields, says):
    page = body(client.get(finished(me, **fields).public_path))
    assert says in page and "Works as expected" not in page and "o/secret" not in page


def test_a_private_repositorys_run_has_no_public_page(client, gateway, me, bot, set_comments):
    set_comments(post=True, report=True)
    private = make_pull(repo="Nascence-Biomed/rockit", number=3)
    run = finished(me, pull=private, project_key="rockit", comment_due=True)
    assert client.get(run.public_path).status_code == 404
    client.force_login(me)
    assert client.get(run.public_path).status_code == 404  # whoever asks
    background.run_once(force=True)
    run.refresh_from_db()
    assert bot.sent == [] and not run.comment_due


def test_a_run_whose_project_is_private_has_none_either(client, gateway, me):
    run = finished(me, project_key="rockit")  # of a public pull request
    assert client.get(run.public_path).status_code == 404


def test_the_report_and_log_are_shown_only_where_the_project_says_they_are_public(
    client, gateway, me, set_comments
):
    run = finished(me)
    name = f"reports/{run.pk}/report.html"
    default_storage.save(name, ContentFile(b"<p>the report</p>"))
    TestRun.objects.filter(pk=run.pk).update(report_key=name)
    set_comments(report=False)
    assert client.get(run.public_path + "/report").status_code == 404
    set_comments(report=True)
    page = body(client.get(run.public_path))
    assert f'src="{run.public_path}/report"' in page and LOG in page
    report = client.get(run.public_path + "/report")
    assert report.content == b"<p>the report</p>"
    assert report["Content-Security-Policy"].startswith("sandbox;")
    assert report["X-Frame-Options"] == "SAMEORIGIN" and "noindex" in report["X-Robots-Tag"]


def test_a_reviews_page(client, gateway):
    page = body(client.get(make_review().public_path))
    for shown in (
        "Agentic review of nightscout/Trio",
        "1 nit",
        "Changes the override list.",
        "A typo.",
        "a.swift",
        "nothing found",
        "It is advice, not an approval.",
        "started by example-dev",
    ):
        assert shown in page, shown
    for absent in ("<form", "<nav", "<script", 'href="/pr/', "record.md"):
        assert absent not in page, absent


def test_a_review_that_failed_or_waits_says_so_without_its_error(client, gateway):
    review = make_review(status="failed", record={}, error="a detail for the people signed in")
    page = body(client.get(review.public_path))
    assert "The review failed." in page and "a detail" not in page
    AgenticReview.objects.update(status="queued")
    assert "Waiting to start." in body(client.get(review.public_path))


def test_what_a_broken_tool_said_stays_inside(client, gateway):
    checks = [{"name": "lint", "result": "fail", "detail": "Error: /srv/app/work/12: no"}]
    page = body(client.get(make_review(record={**RECORD, "checks": checks}).public_path))
    assert "/srv/app" not in page and "it did not pass" in page


def test_the_page_says_what_was_not_checked(client, gateway, me):
    run = finished(me, verdict="partial", gap="profile switching not tested")
    page = body(client.get(run.public_path))
    assert PARTLY in page and "Profile switching not tested" in page


def test_a_run_of_a_project_no_longer_listed_has_no_page(client, gateway, me, use_registry):
    run = finished(me)
    use_registry(DEPLOYED)
    assert client.get(run.public_path).status_code == 404


def test_the_runs_own_page_links_the_public_one(client, gateway, me):
    client.force_login(me)
    run = finished(me)
    assert f'href="{run.public_path}"' in body(client.get(run.path))


# ---------------------------------------------------------------- the bot's comment


def start(client):
    return client.post(
        "/pr/jwoglom/TandemKit/9004/test/start/", {"project": "demo", "strategy": "s"}
    )


def test_a_test_is_commented_on_once_when_it_ends(client, me, bot, use_registry):
    use_registry(DEPLOYED + "\n[projects.demo.status_comments]\npost = true\n")
    client.force_login(me)
    assert start(client).status_code == 302
    run = TestRun.objects.get()
    run.strategy_snapshot["result"] = "scripted_result"
    TestRun.objects.update(driver_used="scripted", strategy_snapshot=run.strategy_snapshot)
    with scripted() as (driver, adapter):
        assert background.run_once(force=True) == "synced"
        assert bot.sent == []  # still running
        driver.status = replace(driver.status, state="completed", conclusion="success")
        adapter.result = replace(adapter.result, verdict="works", comment="### It *works*")
        TestRun.objects.update(synced_at=None)
        background.run_once(force=True)
        background.run_once(force=True)
    ((method, path, text),) = bot.sent
    assert (method, path) == ("POST", "/repos/jwoglom/TandemKit/issues/9004/comments")
    url = f"http://testserver/public/runs/{run.run_uuid}"
    assert text == (
        f"<!-- osaid-review-status-update-comment:{run.run_uuid} -->\n\n"
        "<details><summary>\n"
        "🤖 @someone triggered an agentic test of this PR with Demo Check. "
        "The verdict was: <b>✅  Works as expected</b>.\n\n"
        "</summary>\n<p>\n\n"
        f"An automated test of {run.head_sha_at_request}, not an approval. "
        f"[The run's page]({url}).\n\n"
        "### It *works*\n\n"
        "</p>\n</details>\n"
    )
    run.refresh_from_db()
    assert (run.comment_due, run.comment_url, run.comment_login) == (False, COMMENT, "someone")
    event = AuditEvent.objects.get(action=AuditEvent.RUN_COMMENT)
    assert (event.login, event.run_id, event.detail) == ("someone", run.pk, COMMENT)


def due(user, **kwargs) -> TestRun:
    return finished(user, **{"comment_due": True, "public_url": "https://x/1", **kwargs})


@pytest.mark.parametrize(
    ("fields", "says", "inside"),
    [
        ({"verdict": "broken"}, "<b>❌  Not working as expected</b>.", "Posted only when"),
        ({"verdict": "partial"}, f"<b>🟡  {PARTLY}</b>.", "Posted only when"),
        (
            {"verdict": "partial", "gap": "step <6> of @someone not tested"},
            f"<b>🟡  {PARTLY}: step &lt;6&gt; of @{ZWSP}someone not tested</b>.",
            "Posted only when",
        ),
        ({"verdict": "inconclusive"}, "<b>⚠️  Inconclusive</b>.", "Posted only when"),
        ({"verdict": "", "comment": ""}, "There was no verdict.", "override's name shows"),
        ({"conclusion": "failure"}, "It failed.", "The run failed. There is no verdict."),
        ({"conclusion": "timed_out"}, "It timed out.", "There is no verdict."),
        (
            {"results_state": "missing", "verdict": "", "comment": "", "summary": ""},
            "There was no verdict.",
            "nothing that could be read",
        ),
    ],
)
def test_how_a_test_that_ended_otherwise_reads(
    gateway, me, bot, set_comments, fields, says, inside
):
    set_comments(post=True)
    due(me, **fields)
    background.run_once(force=True)
    ((_, _, text),) = bot.sent
    headline, _, rest = text.partition("</summary>")
    assert headline.rstrip().endswith(says) and inside in rest


def test_a_cancelled_test_gets_no_comment(gateway, me, bot, set_comments):
    set_comments(post=True)
    run = due(me, conclusion="cancelled")
    background.run_once(force=True)
    run.refresh_from_db()
    assert bot.sent == [] and not run.comment_due


@pytest.mark.parametrize(
    ("labels", "says"),
    [
        (["important"] * 4 + ["nit"], "There were 4 important findings and one nit:"),
        (["nit"], "There was one nit:"),
        (["important", "nit", "nit"], "There were one important finding and 2 nits:"),
        (
            ["important", "nit", "pre-existing"],
            "There were one important finding, one nit and one pre-existing issue:",
        ),
        ([], "There were no findings."),
    ],
)
def test_a_reviews_comment_counts_its_findings(gateway, bot, set_comments, labels, says):
    set_comments(post=True)
    findings = [
        {
            "label": label,
            "summary": f"Ask\n@maintainer, no {n}",
            "file": "Sources/a.swift",
            "line": n,
        }
        for n, label in enumerate(labels)
    ]
    review = make_review(
        comment_due=True, public_url="https://x/1", record={**RECORD, "findings": findings}
    )
    background.run_once(force=True)
    background.run_once(force=True)
    ((_, _, text),) = bot.sent
    lines = text.splitlines()
    assert lines[0] == f"<!-- osaid-review-status-update-comment:{review.run_uuid} -->"
    assert lines[2] == "<details><summary>"
    assert lines[3] == f"🤖 @example-dev triggered an agentic review of this PR. {says}"
    assert text.count("- **") == len(labels)
    if "important" in labels:
        first = labels.index("important")
        where = "Sources/a.swift" + (f":{first}" if first else "")
        assert f"- **Important** `{where}`: Ask @\u200bmaintainer, no {first}" in text
    assert "| Secrets (trufflehog) | pass | nothing found |" in text
    assert "**A human review is still pending**" in text and "(https://x/1)" in text
    review.refresh_from_db()
    assert review.comment_url == COMMENT


def test_a_review_that_failed_says_so(gateway, bot, set_comments):
    set_comments(post=True)
    make_review(
        status="failed", record={}, error="inside words", comment_due=True, public_url="https://x/1"
    )
    background.run_once(force=True)
    ((_, _, text),) = bot.sent
    assert "agentic review of this PR. It failed." in text
    assert "inside words" not in text and "https://x/1" not in text


def test_a_review_with_too_many_findings_for_one_comment_says_how_many_are_left(gateway):
    finding = {"label": "nit", "summary": "word " * 200, "file": "a.swift", "line": 1}
    review = make_review(record={**RECORD, "findings": [finding] * 100})
    text = review_comment.body(review, "https://x/1")
    left = 100 - text.count("- **Nit**")
    assert len(text) <= layout.BODY_MAX and 0 < left < 100
    assert "There were 100 nits:" in text and f"_And {left} more, in the whole review._" in text
    assert "**A human review is still pending**" in text


def test_a_reviews_words_stay_on_their_line(gateway):
    summary = "One.\n\n```\n</details>\n<!-- osaid-review-status-update-comment:0 -->"
    text = review_comment.body(make_review(record={**RECORD, "summary": summary}), "https://x/1")
    assert f"**Summary:** One. ``` <{ZWSP}/details> <{ZWSP}!-- osaid" in text
    assert text.count("<!--") == 1


def test_a_check_that_did_not_run_does_not_say_why(gateway):
    checks = [{"name": "lint", "result": "not run", "detail": "no /srv/app/bin/lint"}]
    review = make_review(record={**RECORD, "checks": checks})
    assert "/srv/app" not in review_comment.body(review, "https://x/1")


def test_a_failed_review_asked_for_again_has_an_address_of_its_own(
    client, gateway, me, bot, settings, monkeypatch, set_comments
):
    settings.AUTOFILL_BACKEND = "auto"
    monkeypatch.setattr(offer.model_backends, "active", lambda: "claude")
    monkeypatch.setattr(offer.runner, "spawn", lambda review: None)
    set_comments(post=True)
    failed = make_review(status="failed", record={}, comment_url=COMMENT)
    client.force_login(me)
    tab = "/pr/nightscout/Trio/9001/review/"
    assert COMMENT in body(client.get(tab))
    client.post(tab, {"project": "trio"})
    again = AgenticReview.objects.get()
    assert (again.pk, again.status, again.comment_url) == (failed.pk, "queued", "")
    assert again.comment_due and again.run_uuid != failed.run_uuid
    assert again.public_url.endswith(again.run_uuid)


def test_a_review_started_again_by_a_worker_is_commented_on_once(gateway, bot, set_comments):
    set_comments(post=True)
    make_review(status="running", record={}, comment_due=True)
    background.run_once(force=True)
    AgenticReview.objects.update(status="queued", attempts=1)  # its worker was lost
    background.run_once(force=True)
    AgenticReview.objects.update(status="succeeded", record=RECORD, attempts=2)
    background.run_once(force=True)
    background.run_once(force=True)
    assert len(bot.sent) == 1


def test_the_pages_say_so_before_a_run_starts(client, me, bot, use_registry):
    client.force_login(me)
    post = {"project": "demo", "strategy": "s"}
    for extra, said in (("", False), ("\n[projects.demo.status_comments]\npost = true\n", True)):
        use_registry(DEPLOYED + extra)
        page = body(client.post("/pr/jwoglom/TandemKit/9004/test/", post))
        assert "Start this test?" in page
        assert ("the bot comments on the pull request" in page) is said


def test_a_review_has_no_box_where_the_bot_comments_on_each(
    client, gateway, me, bot, settings, monkeypatch, set_comments
):
    settings.AUTOFILL_BACKEND = "auto"
    monkeypatch.setattr(offer.model_backends, "active", lambda: "claude")
    monkeypatch.setattr(offer.runner, "spawn", lambda review: None)
    client.force_login(me)
    tab = "/pr/nightscout/Trio/9001/review/"
    set_comments(post=False)
    assert 'name="post_comment"' in body(client.get(tab))
    set_comments(post=True)
    page = body(client.get(tab))
    assert 'name="post_comment"' not in page
    assert "the bot comments on the pull request with the findings" in page
    client.post(tab, {"project": "trio", "post_comment": "on"})
    review = AgenticReview.objects.get()
    assert review.comment_due and not review.post_comment  # one comment, not two
    assert review.public_url.endswith(review.public_path)


def test_no_comment_where_the_project_has_none(client, me, bot, use_registry):
    use_registry(DEPLOYED)
    client.force_login(me)
    assert start(client).status_code == 302
    assert not TestRun.objects.get().comment_due


def test_past_and_automatic_runs_get_none(gateway, me, bot, set_comments):
    set_comments(post=True)
    finished(me)
    make_review(trigger="auto")
    background.run_once(force=True)
    assert bot.sent == []


def test_a_comment_that_fails_is_not_repeated_but_can_be_asked_for(
    client, gateway, me, bot, set_comments
):
    set_comments(post=True)
    client.force_login(me)
    run = due(me)
    page = body(client.get(run.path))
    assert "The bot is about to post it" in page and "Post on the pull request</button>" not in page
    bot.error = GitHubUnavailable("it may have gone through")
    background.run_once(force=True)
    bot.error = None
    background.run_once(force=True)
    run.refresh_from_db()
    assert bot.sent == [] and run.comment_error == commenter.UNREACHABLE
    assert "Post on the pull request</button>" in body(client.get(run.path))
    client.post(f"{run.path}comment/")
    ((_, _, text),) = bot.sent
    assert "The verdict was: <b>✅  Works as expected</b>." in text
    assert f"http://testserver{run.public_path}" in text


def test_a_rate_limit_is_waited_out_for_an_hour(gateway, me, bot, set_comments):
    set_comments(post=True)
    run = due(me)
    bot.status, bot.headers = 403, {"X-RateLimit-Remaining": "0"}
    background.run_once(force=True)
    run.refresh_from_db()
    assert run.comment_due and run.comment_error == ""
    TestRun.objects.update(completed_at=timezone.now() - timedelta(hours=2))
    background.run_once(force=True)
    run.refresh_from_db()
    assert not run.comment_due and run.comment_error == commenter.LIMITED


def test_the_button_cannot_post_while_the_bot_does(client, gateway, me, bot, set_comments):
    set_comments(post=True)
    client.force_login(me)
    run = due(me)
    pressed = []

    def send(*args, **kwargs):
        pressed.append(client.post(f"{run.path}comment/").status_code)
        return FakeApp._send(bot, *args, **kwargs)

    bot._send = send
    background.run_once(force=True)
    assert pressed == [409] and len(bot.sent) == 1


@pytest.mark.parametrize("fields", [{"conclusion": "failure"}, {"comment": ""}])
def test_a_refusal_is_said_where_there_is_no_button(client, gateway, me, bot, set_comments, fields):
    set_comments(post=True)
    client.force_login(me)
    run = due(me, **fields)
    bot.status = 403
    background.run_once(force=True)
    page = body(client.get(run.path))
    assert "The bot did not comment on the pull request." in page and commenter.REFUSED in page


def test_a_page_that_checks_the_run_meanwhile_undoes_nothing(gateway, me, bot, set_comments, pair):
    set_comments(post=True)
    driver, _ = pair
    run = make_run(me, state="queued", comment_due=True)
    other = TestRun.objects.filter(pk=run.pk)
    # saved while the page waits for GitHub
    driver.mutate = lambda _: other.update(comment_due=False, comment_url=COMMENT)
    sync.sync_run(run)
    run.refresh_from_db()
    assert (run.comment_due, run.comment_url) == (False, COMMENT)


def test_a_pass_that_read_the_last_asking_says_nothing_of_the_new_one(gateway, bot, set_comments):
    set_comments(post=True)
    read = make_review(status="failed", record={}, comment_due=True)
    AgenticReview.objects.update(created_at=timezone.now(), status="queued")
    autocomment._advance(read)
    assert bot.sent == [] and AgenticReview.objects.get().comment_due


def test_switching_a_project_off_stops_the_comments_not_posted_yet(gateway, me, bot, set_comments):
    set_comments(post=False)
    due(me)
    background.run_once(force=True)
    assert bot.sent == [] and not TestRun.objects.get().comment_due


# ---------------------------------------------------------------- an agent's words in the fold


@pytest.mark.parametrize(
    ("text", "inside"),
    [
        ("a </details> b", f"a <{ZWSP}/details> b"),
        ("<details> never closed", f"<{ZWSP}details> never closed"),
        ("<details><summary>x</summary>y</details>",) * 2,  # a fold of its own
        ("```\n<details>\n```", f"```\n<{ZWSP}details>\n```"),
        ("in code: `</details>`", f"in code: `<{ZWSP}/details>`"),
        ("<!-- osaid-review-status-update-comment:0 -->\na", "a"),
        ("a <!-- mark -->", f"a <{ZWSP}!-- mark -->"),
        ("a <!-- hides the rest", f"a <{ZWSP}!-- hides the rest"),
        ("```swift\nlet a = 1", "```swift\nlet a = 1\n```"),
        ("~~~\na\n~~~\nb",) * 2,
        ("a\n\n ```\nb\n ```\nc",) * 2,
    ],
)
def test_the_details_stay_in_their_fold(text, inside):
    assert layout.contained(text) == inside


@pytest.mark.parametrize("text", ["word " * 50_000, "</details>" * 6_000, "<!--" * 15_000])
def test_a_long_comment_is_cut_and_still_whole(text):
    made = layout.with_agents_text("a" * 64, "h", "ours", text)
    assert len(made) <= layout.BODY_MAX and "<p>\n\nours\n\n" in made
    assert made.endswith("_The comment is cut here._\n\n</p>\n</details>\n")


def test_only_a_github_login_is_mentioned():
    assert layout.mention("jwoglom") == "@jwoglom"
    assert layout.mention("a@b <i>") == f"a@{ZWSP}b &lt;i&gt;"


def test_the_shipped_projects():
    projects = {p.key: p.status_comments for p in get_registry().projects}
    public_harness = StatusCommentSettings(post=True, report=True)
    assert projects["trio"] == projects["loop"] == projects["nocturne"] == public_harness
    assert projects["rockit"] == StatusCommentSettings()


def test_the_migrations_match_the_models():
    call_command("makemigrations", "runs", "reviews", check=True, dry_run=True)
