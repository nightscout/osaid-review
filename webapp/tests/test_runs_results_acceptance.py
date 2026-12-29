"""Extensibility acceptance tests (plan section 10), the following and result halves: 3 (end to
end, with the real driver against mocked GitHub), 7 (missing capabilities) and 9 (a removed
strategy)."""

import io
import json
import re
import zipfile

import pytest
import responses

from adapters.base import Result
from drivers.base import Status
from github.fixtures import Identity
from osaid_review.localmode import LIVE_READ
from pulls.models import PullRequest
from registry.testing import CONNECTIONS
from runs.models import AuditEvent, TestRun
from tests.conftest import make_gateway
from tests.follow_helpers import scripted, synced
from tests.pulls_helpers import body, post

API = "https://api.github.com"
RUNNER = f"{API}/repos/example-org/runner"
BLOB = "https://blob.example.net/artifacts/abc"
PR = "/pr/nightscout/Trio/9001/"
TOKEN = "test-token"

DEMO = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ team = "nightscout/trio-codeowners" }]
root = "nightscout/Trio"
base_branch = "dev"
discover = "none"

[projects.demo.strategies.flow]
label = "Workflow test"
summary = "Runs a workflow."
runs_on = "A hosted runner"
typical_minutes = [5, 10]
max_per_user = 4
driver = "github_workflow"
connection = "main"
result = "osaid_review_result"
repo = "example-org/runner"
workflow = "test.yml"
ref = "main"
job = "test"

[projects.demo.strategies.flow.pr_inputs]
root = { pr = "{pr.url}" }

[[projects.demo.strategies.flow.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 100

[[projects.demo.strategies.flow.fields]]
input = "mode"
label = "Mode"
type = "choice"
default = "fast"
choices = [{ value = "fast", label = "Fast" }, { value = "slow", label = "Slow" }]

[[projects.demo.strategies.flow.fields]]
input = "retries"
label = "Retries"
type = "number"
min = 0
max = 3
default = 1
"""
)


def zipped(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def github():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


# ---------------------------------------------------------------- 3: a strategy by config alone


def test_3_a_workflow_strategy_is_followed_to_a_result_end_to_end(
    local_client, local_mode, use_gateway, use_registry, settings, github
):
    settings.GITHUB_TOKEN = TOKEN
    use_gateway(make_gateway(**{"example-dev": Identity(teams={"nightscout/trio-codeowners"})}))
    local_mode(LIVE_READ)  # the strategy's own driver runs it, with the developer's token
    use_registry(DEMO)
    client = local_client

    # the form: three fields of different types, validated
    html = body(client.get(PR + "testing/new/?project=demo&strategy=flow"))
    assert '<textarea name="f_notes"' in html
    assert 'name="f_mode" value="slow"' in html
    assert 'type="number" name="f_retries"' in html
    data = {"project": "demo", "strategy": "flow"}
    assert "less than or equal to 3" in body(post(client, PR + "test/", **data, f_retries="9"))
    assert not TestRun.objects.exists()

    # the dispatch: one POST to GitHub, with the token of the connection and the declared inputs
    github.post(
        f"{RUNNER}/actions/workflows/test.yml/dispatches",
        json={
            "workflow_run_id": 900,
            "run_url": f"{RUNNER}/actions/runs/900",
            "html_url": "https://github.com/example-org/runner/actions/runs/900",
        },
    )
    confirm = post(client, PR + "test/", **data, f_notes="look at it", f_mode="slow", f_retries="2")
    assert confirm.status_code == 200
    assert "This starts a real run on GitHub Actions" in body(confirm)
    response = post(
        client, PR + "test/start/", **data, f_notes="look at it", f_mode="slow", f_retries="2"
    )
    run = TestRun.objects.get()
    assert response.status_code == 302 and response["Location"] == run.path
    (dispatch,) = [c for c in github.calls if c.request.method == "POST"]
    sent = json.loads(dispatch.request.body)
    assert sent["inputs"] == {
        "pr": "https://github.com/nightscout/Trio/pull/9001",
        "notes": "look at it",
        "mode": "slow",
        "retries": "2",
    }
    assert dispatch.request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert (run.state, run.driver_used, run.external_id) == ("queued", "github_workflow", "900")

    # following it: GitHub says it is running, with one step
    github.get(
        f"{RUNNER}/actions/runs/900",
        json={"status": "in_progress", "run_started_at": "2026-11-25T12:00:05Z"},
    )
    github.get(
        f"{RUNNER}/actions/runs/900/jobs",
        json={
            "jobs": [
                {
                    "name": "test",
                    "status": "in_progress",
                    "started_at": "2026-11-25T12:00:00Z",
                    "steps": [{"name": "Test <it>", "status": "in_progress"}],
                }
            ]
        },
    )
    page = body(client.get(run.path))
    assert ">Running<" in page and "Test &lt;it&gt;" in page and "data-run-poll" in page
    assert "Cancel run" in page  # the strategy's driver can cancel, and I started it

    # it finishes; the request that sees it collects the result from the artifact
    github.replace(
        responses.GET,
        f"{RUNNER}/actions/runs/900",
        json={
            "status": "completed",
            "conclusion": "success",
            "run_started_at": "2026-11-25T12:00:05Z",
            "updated_at": "2026-11-25T12:20:00Z",
        },
    )
    github.replace(
        responses.GET,
        f"{RUNNER}/actions/runs/900/jobs",
        json={
            "jobs": [
                {
                    "name": "test",
                    "status": "completed",
                    "runner_name": "mac",
                    "steps": [
                        {
                            "name": "Test <it>",
                            "status": "completed",
                            "conclusion": "success",
                            "started_at": "2026-11-25T12:00:00Z",
                            "completed_at": "2026-11-25T12:19:00Z",
                        }
                    ],
                }
            ]
        },
    )
    head = PullRequest.objects.get(repository__full_name="nightscout/Trio", number=9001).head_sha
    result = {
        "schema": 1,
        "verdict": "works",
        "summary": "Everything behaved <b>as described</b>.",
        "report": "report.html",
        "comment": "comment.md",
        "tested": [{"repo": "nightscout/Trio", "sha": head}],
    }
    blob = zipped(
        {
            "result.json": json.dumps(result),
            "report.html": "<h1>The report</h1>",
            "comment.md": "### Works\nPosted by a person.",
        }
    )
    github.get(
        f"{RUNNER}/actions/runs/900/artifacts",
        json={
            "total_count": 1,
            "artifacts": [
                {
                    "id": 7,
                    "name": "osaid-review-result",
                    "size_in_bytes": len(blob),
                    "expired": False,
                    "archive_download_url": f"{RUNNER}/actions/artifacts/7/zip",
                }
            ],
        },
    )
    github.get(
        f"{RUNNER}/actions/artifacts/7/zip", status=302, headers={"Location": f"{BLOB}?sig=x"}
    )
    github.get(BLOB, body=blob)
    synced(run, 60)
    status = client.get(f"/runs/{run.pk}/status.json").json()
    assert status["done"] is True and status["state"] == "completed"

    run.refresh_from_db()
    assert (run.verdict, run.results_state) == ("works", "stored")
    page = body(client.get(run.path))
    assert "stamp-works" in page and "Works as expected" in page
    assert "Everything behaved &lt;b&gt;as described&lt;/b&gt;." in page
    assert "the commit this test was started on" not in re.sub(r"<[^>]+>", "", page)
    assert f'<iframe class="report-frame" sandbox="" src="/runs/{run.pk}/report"' in page
    assert "### Works" in page and "Nothing is posted to GitHub by this tool." in page
    assert client.get(f"/runs/{run.pk}/report").content == b"<h1>The report</h1>"
    # nothing but the strategy's connection token went to GitHub, and the user's was never used
    assert {
        c.request.headers["Authorization"] for c in github.calls if c.request.url.startswith(API)
    } == {f"Bearer {TOKEN}"}
    artifact_calls = [c for c in github.calls if "/artifacts/7/zip" in c.request.url]
    assert len(artifact_calls) == 1  # collected once


# ---------------------------------------------------------------- 7: missing capabilities

NO_EXTRAS = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ team = "nightscout/trio-codeowners" }]
root = "nightscout/Trio"
base_branch = "dev"
discover = "none"

[projects.demo.strategies.plain]
label = "Plain check"
summary = "Runs somewhere that tells us little."
runs_on = "Somewhere"
typical_minutes = [10, 20]
max_per_user = 4
driver = "scripted"
result = "scripted_result"
"""
)


def test_7_a_strategy_without_steps_cancel_or_a_verdict_gives_a_page_with_those_sections_absent(
    client, gateway, use_registry, django_user_model
):
    with scripted(driver_capabilities=(), provides=("report",)) as (driver, adapter):
        use_registry(NO_EXTRAS)
        user = django_user_model.objects.create(username="someone")
        client.force_login(user)
        form = body(client.get(PR + "testing/?project=demo"))
        assert "Demo · Plain check" in form
        post(client, PR + "test/start/", project="demo", strategy="plain")
        run = TestRun.objects.get()
        assert run.capabilities == frozenset() and run.provides == {"report"}

        # queued, running, finished: every stage renders, and none of them has a step list or Cancel
        driver.status = Status(state="queued")
        stages = [body(client.get(run.path))]
        driver.status = Status(state="in_progress")
        synced(run, 60)
        stages.append(body(client.get(run.path)))
        for page in stages:
            assert (
                "Cancel run" not in page and "step-name" not in page and 'class="steps"' not in page
            )
            assert "data-run-poll" in page
        assert "Waiting for a free machine" in stages[0]
        assert "Running " in stages[1] and "usually 10 to 20 minutes" in stages[1]
        assert "This strategy does not report individual steps." in stages[1]
        assert post(client, f"/runs/{run.pk}/cancel/").status_code == 409

        driver.status = Status(state="completed", conclusion="success")
        adapter.result = Result(summary="Hidden", comment="Hidden", report=b"<p>Only a report</p>")
        synced(run, 60)
        page = body(client.get(run.path))
        assert "This strategy produces a report, not a verdict." in page
        assert "<iframe" in page and "Open in a new tab" in page
        assert "stamp" not in page and "Hidden" not in page
        assert "summary-title" not in page and "comment-title" not in page
        assert "Cancel run" not in page and "data-run-poll" not in page
        assert client.get(f"/runs/{run.pk}/report").content == b"<p>Only a report</p>"
        # and the lists cope with it
        assert client.get("/runs/").status_code == 200
        assert client.get(PR + "testing/?project=demo").status_code == 200
        assert client.get(f"/runs/{run.pk}/status.json").json()["steps"] == []


# ---------------------------------------------------------------- 9: a removed strategy


def test_9_a_run_whose_strategy_was_removed_renders_marked_retired_and_cannot_be_run_again(
    client, gateway, use_registry, django_user_model
):
    with scripted(driver_capabilities=(), provides=("report",)) as (driver, adapter):
        adapter.result = Result(report=b"<p>Kept</p>")
        use_registry(NO_EXTRAS)
        user = django_user_model.objects.create(username="someone")
        client.force_login(user)
        driver.status = Status(state="completed", conclusion="success")
        post(
            client,
            PR + "test/start/",
            project="demo",
            strategy="plain",
        )
        run = TestRun.objects.get()
        client.get(run.path)  # collected while the strategy still exists
        run.refresh_from_db()
        assert run.results_state == "stored"

        # the strategy leaves the config (the project stays)
        use_registry(NO_EXTRAS.split("[projects.demo.strategies.plain]")[0])
        page = body(client.get(run.path))
        assert "Plain check of" in page and '<span class="tag">retired</span>' in page
        assert "This strategy has been retired. The result is kept; it cannot be run again." in page
        assert "Choose a current strategy on the pull request." in page
        assert "Test again with these options" not in page
        assert "<iframe" in page  # the result is kept
        assert client.get(f"/runs/{run.pk}/report").content == b"<p>Kept</p>"
        assert client.get("/runs/").status_code == 200
        assert "retired" in body(client.get("/runs/"))
        assert "retired" in body(client.get(PR + "testing/"))

        # the prefill refuses: nothing is selected or filled in, and the page says why
        old_link = f"{PR}testing/?project=demo&strategy=demo/plain&rerun={run.pk}"
        prefill = body(client.get(old_link, follow=True))
        assert "This strategy has been retired." in prefill
        assert "Options filled in" not in prefill and 'id="form-s-demo-plain"' not in prefill

        # and so does the start, however it is crafted
        before = TestRun.objects.count()
        assert post(client, PR + "test/start/", project="demo", strategy="plain").status_code == 400
        assert post(client, PR + "test/", project="demo", strategy="plain").status_code == 400
        assert TestRun.objects.count() == before
        refusal = AuditEvent.objects.filter(action="start_refused").latest("at")
        assert refusal.detail == "That test strategy does not exist."
