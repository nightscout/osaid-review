"""The public page of a run (publicruns.views) and the bot's status line that links it
(publicruns.line). GitHub is a stand-in throughout: nothing is posted anywhere."""

import re
from dataclasses import replace
from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.utils import timezone

from github import GitHubUnavailable, commenter
from publicruns import line
from registry import get_registry
from registry.model import StatusLineSettings
from reviews import offer
from reviews.models import AgenticReview
from runs import background, sync
from runs.models import AuditEvent, TestRun
from tests.autofill_helpers import person
from tests.follow_helpers import SHA, make_pull, make_run, scripted
from tests.pulls_helpers import body
from tests.runs_helpers import DEPLOYED

pytestmark = pytest.mark.django_db

COMMENT = "https://github.com/nightscout/Trio/pull/9001#issuecomment-77"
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
def set_lines(use_registry):
    def set_to(**kwargs):
        registry = get_registry()
        lines = StatusLineSettings(**kwargs)
        projects = tuple(replace(p, status_lines=lines) for p in registry.projects)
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


def test_anyone_with_the_address_reads_the_run_and_only_the_run(client, gateway, me):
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


def test_a_private_repositorys_run_has_no_public_page(client, gateway, me, bot, set_lines):
    set_lines(post=True, report=True)
    private = make_pull(repo="Nascence-Biomed/rockit", number=3)
    run = finished(me, pull=private, project_key="rockit", status_line="due")
    assert client.get(run.public_path).status_code == 404
    client.force_login(me)
    assert client.get(run.public_path).status_code == 404  # whoever asks
    background.run_once(force=True)
    run.refresh_from_db()
    assert bot.sent == [] and run.status_line == ""


def test_a_run_whose_project_is_private_has_none_either(client, gateway, me):
    run = finished(me, project_key="rockit")  # of a public pull request
    assert client.get(run.public_path).status_code == 404


def test_the_report_and_log_are_shown_only_where_the_project_says_they_are_public(
    client, gateway, me, set_lines
):
    run = finished(me)
    name = f"reports/{run.pk}/report.html"
    default_storage.save(name, ContentFile(b"<p>the report</p>"))
    TestRun.objects.filter(pk=run.pk).update(report_key=name)
    assert client.get(run.public_path + "/report").status_code == 404
    set_lines(report=True)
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
    assert "/srv/app" not in page and "It did not pass" in page


def test_a_run_of_a_project_no_longer_listed_has_no_page(client, gateway, me, use_registry):
    run = finished(me)
    use_registry(DEPLOYED)
    assert client.get(run.public_path).status_code == 404


def test_the_runs_own_page_links_the_public_one(client, gateway, me):
    client.force_login(me)
    run = finished(me)
    assert f'href="{run.public_path}"' in body(client.get(run.path))


# ---------------------------------------------------------------- the status line


def start(client):
    return client.post(
        "/pr/jwoglom/TandemKit/9004/test/start/", {"project": "demo", "strategy": "s"}
    )


def test_starting_a_test_posts_one_line_and_its_end_edits_it(client, me, bot, use_registry):
    use_registry(DEPLOYED + "\n[projects.demo.status_lines]\npost = true\n")
    client.force_login(me)
    assert start(client).status_code == 302
    run = TestRun.objects.get()
    assert run.status_line == "due" and bot.sent == []  # nobody waits for the post
    run.strategy_snapshot["result"] = "scripted_result"
    TestRun.objects.update(driver_used="scripted", strategy_snapshot=run.strategy_snapshot)
    with scripted() as (driver, adapter):
        assert background.run_once(force=True) == "synced"
        ((method, path, text),) = bot.sent
        url = f"http://testserver/public/runs/{run.run_uuid}"
        assert (method, path) == ("POST", "/repos/jwoglom/TandemKit/issues/9004/comments")
        assert text.startswith(f"**someone** triggered [Demo Check]({url})\n<!--")
        background.run_once(force=True)
        assert len(bot.sent) == 1  # still running: nothing more to say

        driver.status = replace(driver.status, state="completed", conclusion="success")
        adapter.result = replace(adapter.result, verdict="works")
        TestRun.objects.update(synced_at=None)
        background.run_once(force=True)
    _, (method, path, text) = bot.sent
    assert (method, path) == ("PATCH", "/repos/jwoglom/TandemKit/issues/comments/77")
    assert text.splitlines()[:2] == [
        f"**someone** triggered [Demo Check]({url})",
        f"[Demo Check]({url}) complete: Works as expected",
    ]
    background.run_once(force=True)
    assert len(bot.sent) == 2
    run.refresh_from_db()
    assert (run.status_line, run.status_comment_url) == ("ended", COMMENT)
    events = AuditEvent.objects.filter(action=AuditEvent.STATUS_LINE)
    assert [(e.login, e.run_id, e.detail) for e in events] == [("someone", run.pk, COMMENT)] * 2


def test_the_confirm_page_says_so_only_where_a_line_is_posted(client, me, bot, use_registry):
    client.force_login(me)
    post = {"project": "demo", "strategy": "s"}
    for extra, said in (("", False), ("\n[projects.demo.status_lines]\npost = true\n", True)):
        use_registry(DEPLOYED + extra)
        page = body(client.post("/pr/jwoglom/TandemKit/9004/test/", post))
        assert "Start this test?" in page
        assert ("that anyone can open" in page) is said


def test_no_line_where_the_project_has_none(client, me, bot, use_registry):
    use_registry(DEPLOYED)
    client.force_login(me)
    assert start(client).status_code == 302
    background.run_once(force=True)
    assert TestRun.objects.get().status_line == "" and bot.sent == []


def test_past_and_automatic_runs_get_no_line(gateway, me, bot, set_lines):
    set_lines(post=True)
    finished(me)
    make_review(trigger="auto")
    background.run_once(force=True)
    assert bot.sent == []


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({}, "complete: Works as expected"),
        ({"verdict": "broken"}, "complete: Not working as expected"),
        ({"verdict": ""}, "complete: No verdict"),
        ({"conclusion": "failure"}, "failed"),
        ({"conclusion": "timed_out"}, "timed out"),
        ({"conclusion": "cancelled"}, "cancelled"),
    ],
)
def test_a_run_over_before_its_line_was_posted_gets_both_at_once(
    gateway, me, bot, set_lines, fields, says
):
    set_lines(post=True)
    finished(me, status_line="due", public_url="https://x/1", **fields)
    background.run_once(force=True)
    background.run_once(force=True)
    ((method, _, text),) = bot.sent
    assert method == "POST"
    assert text.splitlines()[1] == f"[Trio Simulator test](https://x/1) {says}"


@pytest.mark.parametrize(
    ("fields", "says"),
    [({}, "complete: 1 nit"), ({"status": "failed", "record": {}}, "failed")],
)
def test_a_reviews_line(gateway, bot, set_lines, fields, says):
    set_lines(post=True)
    make_review(
        status_line="started", public_url="https://x/1", status_comment_url=COMMENT, **fields
    )
    background.run_once(force=True)
    ((method, _, text),) = bot.sent
    assert method == "PATCH"
    assert text.splitlines()[:2] == [
        "**example-dev** triggered [Agentic review](https://x/1)",
        f"[Agentic review](https://x/1) {says}",
    ]


def test_a_review_started_again_by_a_worker_posts_nothing_more(gateway, bot, set_lines):
    set_lines(post=True)
    make_review(status="running", record={}, status_line="due", public_url="https://x/1")
    background.run_once(force=True)
    AgenticReview.objects.update(status="queued", attempts=1)  # its worker was lost
    background.run_once(force=True)
    AgenticReview.objects.update(status="running", attempts=2)
    background.run_once(force=True)
    assert len(bot.sent) == 1


def test_a_post_that_fails_is_never_repeated(gateway, me, bot, set_lines):
    set_lines(post=True)
    bot.error = GitHubUnavailable("it may have gone through")
    run = finished(me, state="in_progress", conclusion="", status_line="due")
    background.run_once(force=True)
    bot.error = None
    TestRun.objects.update(state="completed", conclusion="success")
    background.run_once(force=True)
    run.refresh_from_db()
    assert bot.sent == []
    assert (run.status_line, run.status_error) == ("", commenter.UNREACHABLE)


def test_a_page_that_checks_the_run_meanwhile_undoes_no_line(gateway, me, bot, set_lines, pair):
    set_lines(post=True)
    driver, _ = pair
    run = make_run(me, state="queued", status_line="due", public_url="https://x/1")
    driver.mutate = lambda _: line.catch_up()  # posted while the page waits for GitHub
    sync.sync_run(run)
    line.catch_up()
    run.refresh_from_db()
    assert [sent[0] for sent in bot.sent] == ["POST"]
    assert (run.status_line, run.status_comment_url) == ("started", COMMENT)


def test_a_failed_reviews_comment_ends_before_it_is_asked_for_again(
    client, gateway, me, bot, set_lines, settings, monkeypatch
):
    set_lines(post=True)
    settings.AUTOFILL_BACKEND = "auto"
    monkeypatch.setattr(offer.model_backends, "active", lambda: "claude")
    monkeypatch.setattr(offer.runner, "spawn", lambda review: None)
    pull = make_pull(head_sha=gateway.get_pull("nightscout/Trio", 9001).head_sha)
    review = make_review(status="failed", record={}, head_sha=pull.head_sha)
    AgenticReview.objects.update(
        status_line="started", public_url="https://x/1", status_comment_url=COMMENT
    )
    client.force_login(me)
    client.post("/pr/nightscout/Trio/9001/review/", {"project": "trio"})
    line.catch_up()
    (first, _, ended), (second, _, again) = bot.sent
    assert (first, second) == ("PATCH", "POST")
    assert ended.splitlines()[1].endswith(" failed")
    assert again.startswith("**someone** triggered [Agentic review](")
    review.refresh_from_db()
    assert review.status == "queued" and review.requested_login == "someone"


def test_a_pass_that_read_the_last_asking_says_nothing_of_the_new_one(gateway, bot, set_lines):
    set_lines(post=True)
    read = make_review(status="failed", record={}, status_line="due", public_url="https://x/1")
    AgenticReview.objects.update(created_at=timezone.now(), status="queued")
    line.bring_up_to_date(read)
    assert bot.sent == []


def test_an_edit_is_tried_again_while_github_cannot_be_reached(gateway, me, bot, set_lines):
    set_lines(post=True)
    run = finished(me, status_line="started", status_comment_url=COMMENT)
    bot.error = GitHubUnavailable("simulated")
    background.run_once(force=True)
    run.refresh_from_db()
    assert run.status_line == "started"
    TestRun.objects.update(completed_at=timezone.now() - timedelta(hours=2))
    background.run_once(force=True)
    run.refresh_from_db()
    assert run.status_line == "ended"  # given up on


def test_an_edit_waits_out_githubs_rate_limit(gateway, me, bot, set_lines):
    set_lines(post=True)
    run = finished(me, status_line="started", status_comment_url=COMMENT)
    bot.status, bot.headers = 403, {"X-RateLimit-Remaining": "0"}
    background.run_once(force=True)
    run.refresh_from_db()
    assert run.status_line == "started"


def test_a_deleted_comment_stays_deleted(gateway, me, bot, set_lines):
    set_lines(post=True)
    run = finished(me, status_line="started", status_comment_url=COMMENT)
    bot.status = 404
    background.run_once(force=True)
    background.run_once(force=True)
    run.refresh_from_db()
    assert run.status_line == "ended" and [sent[0] for sent in bot.sent] == ["PATCH"]


def test_switching_a_project_off_stops_what_was_not_said_yet(gateway, me, bot, set_lines):
    set_lines(post=False)
    finished(me, status_line="due")
    finished(me, status_line="started", status_comment_url=COMMENT)
    background.run_once(force=True)
    assert bot.sent == []
    assert set(TestRun.objects.values_list("status_line", flat=True)) == {""}


def test_the_shipped_projects():
    projects = {p.key: p.status_lines for p in get_registry().projects}
    private_harness = StatusLineSettings(post=True, report=False)
    assert projects["trio"] == projects["loop"] == private_harness
    assert projects["nocturne"] == StatusLineSettings(post=True, report=True)
    assert projects["rockit"] == StatusLineSettings()


def test_the_migrations_match_the_models():
    call_command("makemigrations", "runs", "reviews", check=True, dry_run=True)
