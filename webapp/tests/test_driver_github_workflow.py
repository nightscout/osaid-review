"""The github_workflow driver, against canned HTTP (the `responses` library): no real network.

Nothing here writes to GitHub for real: every dispatch and cancel goes to a mock.
"""

import io
import json
import logging
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
import responses

import adapters
import drivers
from drivers import github_workflow
from drivers.artifacts import MAX_ARTIFACT_BYTES
from drivers.base import ArtifactTooLarge, Started, Status, Step
from github.gateway import GitHubUnavailable, NotFound
from osaid_review.localmode import LIVE_READ, OFFLINE
from registry.testing import CONNECTIONS, use_registry

API = "https://api.github.com"
TOKEN = "ghp_SECRETSECRETSECRET1234567890"
BLOB = "https://blob.example.net/artifacts/abc"
SIGNED = f"{BLOB}?sig=PRESIGNEDSECRET"
REPO = "example-org/runner"
BASE = f"{API}/repos/{REPO}"
RUNS = f"{BASE}/actions/runs"
NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
MiB = 1024 * 1024

driver = drivers.get_driver("github_workflow")


@dataclass
class StandIn:
    """The parts of a TestRun a driver may use."""

    snapshot: dict
    pk: int = 41
    created_at: datetime = NOW
    project_key: str = "demo"
    strategy_key: str = "check"
    driver_state: dict = field(default_factory=dict)

    @property
    def strategy_snapshot(self):
        return self.snapshot


def make_run(connection="main", match="e2e: {inputs.target}{inputs.extra}", **config) -> StandIn:
    driver_config = {
        "repo": REPO,
        "workflow": "e2e.yml",
        "ref": "main",
        "job": "e2e",
        **config,
    }
    if match:
        driver_config["match_run_name"] = match
    return StandIn(
        {
            "driver_config": driver_config,
            "connection": connection,
            "result": "osaid_review_result",
        }
    )


@pytest.fixture(autouse=True)
def live_read(settings, monkeypatch):
    settings.LOCAL_MODE = LIVE_READ
    settings.GITHUB_TOKEN = TOKEN
    monkeypatch.setattr(github_workflow, "_now", lambda: NOW)


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def dispatch_url(workflow="e2e.yml"):
    return f"{BASE}/actions/workflows/{workflow}/dispatches"


def body_of(call):
    return json.loads(call.request.body)


# ---------------------------------------------------------------- start


class TestStart:
    def test_the_dispatch_is_what_github_documents(self, mocked):
        mocked.post(
            dispatch_url(),
            json={"workflow_run_id": 777, "run_url": f"{RUNS}/777", "html_url": "x"},
        )
        run = make_run()
        started = driver.start(run, {"target": "https://example.org/pr/1", "count": 3, "ok": True})
        assert started == Started(
            external_id="777", url=f"https://github.com/{REPO}/actions/runs/777"
        )
        (call,) = mocked.calls
        assert call.request.method == "POST"
        assert call.request.url == dispatch_url()
        assert body_of(call) == {
            "ref": "main",
            "inputs": {"target": "https://example.org/pr/1", "count": "3", "ok": "True"},
            "return_run_details": True,
        }
        headers = call.request.headers
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert headers["Accept"] == "application/vnd.github+json"
        assert headers["X-GitHub-Api-Version"] == "2022-11-28"
        assert call.request.req_kwargs["timeout"] == (5, 15)

    def test_every_input_is_sent_as_a_string(self, mocked):
        mocked.post(dispatch_url(), status=204)
        driver.start(make_run(), {"a": 1, "b": 2.5, "c": None, "d": ["x"], "e": "s"})
        sent = body_of(mocked.calls[0])["inputs"]
        assert all(isinstance(key, str) and isinstance(value, str) for key, value in sent.items())

    def test_the_run_remembers_the_dispatch_time_and_its_inputs(self, mocked):
        mocked.post(dispatch_url(), json={"workflow_run_id": 5})
        run = make_run()
        driver.start(run, {"target": "t"})
        assert run.driver_state["dispatched_at"] == "2026-11-25T12:00:00Z"
        assert run.driver_state["inputs"] == {"target": "t"}
        assert run.driver_state["run_id"] == "5"

    @pytest.mark.parametrize(
        "details",
        [
            {"workflow_run_id": 777, "run_url": f"{RUNS}/777", "html_url": "https://github.com/x"},
            {"workflow_run_id": "777"},
            {"run_id": 777, "html_url": f"https://github.com/{REPO}/actions/runs/777"},
            {"run_url": f"{RUNS}/777"},
            {"html_url": f"https://github.com/{REPO}/actions/runs/777"},
            {"id": 777},
            {"id": 1, "run_url": f"{RUNS}/777"},  # `id` may be the workflow's: the url wins
        ],
        ids=[
            "documented",
            "string",
            "run_id",
            "run_url",
            "html_url",
            "id",
            "id_overruled",
        ],
    )
    def test_each_plausible_shape_of_the_details_gives_the_run_id(self, mocked, details):
        mocked.post(dispatch_url(), json=details)
        started = driver.start(make_run(), {})
        assert started.ok and started.external_id == "777"
        assert started.url.startswith("https://github.com/")

    def test_the_page_address_github_gives_is_used_only_if_it_is_on_github(self, mocked):
        good = f"https://github.com/{REPO}/actions/runs/777"
        mocked.post(dispatch_url(), json={"workflow_run_id": 777, "html_url": good})
        assert driver.start(make_run(), {}).url == good
        for bad in ("https://evil.example/actions/runs/777", "javascript:alert(1)", 7, None):
            mocked.replace(
                responses.POST, dispatch_url(), json={"workflow_run_id": 777, "html_url": bad}
            )
            assert driver.start(make_run(), {}).url == good

    def test_a_204_has_no_id_yet(self, mocked):
        mocked.post(dispatch_url(), status=204)
        run = make_run()
        started = driver.start(run, {"target": "t"})
        assert started.ok and started.external_id is None and started.url is None
        assert "run_id" not in run.driver_state

    @pytest.mark.parametrize("body", ["not json", "[]", '{"nothing": 1}', '{"workflow_run_id": 0}'])
    def test_a_200_without_an_id_is_treated_like_a_204(self, mocked, body):
        mocked.post(dispatch_url(), status=200, body=body)
        started = driver.start(make_run(), {})
        assert started.ok and started.external_id is None

    def test_a_refusal_carries_the_status_and_githubs_short_message(self, mocked):
        mocked.post(
            dispatch_url(),
            status=422,
            json={"message": "Workflow does not have 'workflow_dispatch' trigger"},
        )
        started = driver.start(make_run(), {})
        assert not started.ok
        assert started.failure == (
            "GitHub answered 422. Workflow does not have 'workflow_dispatch' trigger"
        )

    def test_a_long_or_odd_message_is_cut_down_and_a_body_is_never_dumped(self, mocked):
        mocked.post(dispatch_url(), status=422, json={"message": "x" * 5000 + "\x1b[31m\nred"})
        failure = driver.start(make_run(), {}).failure
        assert failure.startswith("GitHub answered 422. xxx") and len(failure) < 260
        assert "\x1b" not in failure and "\n" not in failure
        mocked.replace(responses.POST, dispatch_url(), status=400, json={"errors": ["secret"]})
        assert driver.start(make_run(), {}).failure == "GitHub answered 400."
        mocked.replace(responses.POST, dispatch_url(), status=400, body="<html>secret</html>")
        assert driver.start(make_run(), {}).failure == "GitHub answered 400."
        mocked.replace(responses.POST, dispatch_url(), status=400, json={"message": 5})
        assert driver.start(make_run(), {}).failure == "GitHub answered 400."

    def test_a_message_that_contains_the_token_is_left_out(self, mocked):
        mocked.post(dispatch_url(), status=401, json={"message": f"Bad credentials {TOKEN}"})
        failure = driver.start(make_run(), {}).failure
        assert failure == "GitHub answered 401."
        assert TOKEN not in failure

    @pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 502, 503])
    def test_a_failure_is_never_retried(self, mocked, status):
        mocked.post(dispatch_url(), status=status, headers={"Retry-After": "1"})
        started = driver.start(make_run(), {})
        assert started.failure.startswith(f"GitHub answered {status}.")
        assert len(mocked.calls) == 1

    def test_a_redirect_is_a_failure_not_a_second_request(self, mocked):
        mocked.post(dispatch_url(), status=307, headers={"Location": f"{API}/repositories/1"})
        assert driver.start(make_run(), {}).failure.startswith("GitHub answered 307.")
        assert len(mocked.calls) == 1

    def test_an_unreachable_github_says_it_is_not_known_whether_it_started(self, mocked):
        import requests

        mocked.post(dispatch_url(), body=requests.Timeout("slow"))
        started = driver.start(make_run(), {})
        assert not started.ok and "not known whether the test started" in started.failure
        assert len(mocked.calls) == 1

    def test_the_strategys_own_connection_is_the_one_used(self, mocked, monkeypatch):
        asked = []
        tokens = {"alpha": "tokenA", "beta": "tokenB"}

        def token_for(name):
            asked.append(name)
            return tokens[name]

        monkeypatch.setattr(github_workflow, "connection_token", token_for)
        mocked.post(dispatch_url(), status=204)
        driver.start(make_run(connection="alpha"), {})
        driver.start(make_run(connection="beta"), {})
        assert asked == ["alpha", "beta"]
        assert [c.request.headers["Authorization"] for c in mocked.calls] == [
            "Bearer tokenA",
            "Bearer tokenB",
        ]

    @pytest.mark.parametrize("mode", [OFFLINE, None])
    def test_with_no_connection_available_nothing_is_sent(self, mocked, settings, mode):
        settings.LOCAL_MODE = mode
        started = driver.start(make_run(), {})
        assert not started.ok and "connection is not available" in started.failure
        assert len(mocked.calls) == 0

    def test_a_badly_formed_repository_or_workflow_sends_nothing(self, mocked):
        for config in ({"repo": "../x/y"}, {"repo": "nope"}, {"workflow": "../../x"}):
            assert not driver.start(make_run(**config), {}).ok
        assert len(mocked.calls) == 0

    def test_the_workflow_name_is_one_path_segment(self, mocked):
        mocked.post(f"{BASE}/actions/workflows/123456/dispatches", status=204)
        assert driver.start(make_run(workflow="123456"), {}).ok


# ---------------------------------------------------------------- finding a run (204)


def run_row(run_id, name, created, **extra):
    return {
        "id": run_id,
        "name": name,
        "display_title": name,
        "event": "workflow_dispatch",
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        **extra,
    }


def listing(*rows):
    return {"total_count": len(rows), "workflow_runs": list(rows)}


def started_run(**kwargs) -> StandIn:
    run = make_run(**kwargs)
    run.driver_state.update(
        dispatched_at="2026-11-25T12:00:00Z", inputs={"target": "https://example.org/pr/1"}
    )
    return run


def mock_run(mocked, run_id=900, **fields):
    mocked.get(
        f"{RUNS}/{run_id}",
        json={"id": run_id, "status": "queued", "conclusion": None, **fields},
    )


class TestCorrelation:
    LIST = f"{BASE}/actions/workflows/e2e.yml/runs"

    def test_the_newest_run_with_the_rendered_name_is_adopted(self, mocked):
        # "e2e: {inputs.target}{inputs.extra}": extra was not sent, so it renders empty
        name = "e2e: https://example.org/pr/1"
        mocked.get(
            self.LIST,
            json=listing(
                run_row(1, name, NOW - timedelta(minutes=5)),  # before the dispatch
                run_row(2, "e2e: another", NOW + timedelta(seconds=3)),
                run_row(3, name, NOW + timedelta(seconds=2)),
                run_row(4, name, NOW + timedelta(seconds=4)),  # the newest
                run_row(5, name, NOW + timedelta(seconds=9), event="push"),
            ),
        )
        mock_run(mocked, 4, html_url=f"https://github.com/{REPO}/actions/runs/4")
        run = started_run()
        status = driver.sync(run)
        assert run.driver_state["run_id"] == "4"
        assert status.external_id == "4"
        assert status.external_url == f"https://github.com/{REPO}/actions/runs/4"
        query = mocked.calls[0].request.url
        assert "event=workflow_dispatch" in query
        assert "created=%3E%3D2026-11-25T11%3A59%3A50Z" in query  # dispatch less 10 s of skew
        assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_once_found_the_run_is_not_looked_for_again(self, mocked):
        mocked.get(self.LIST, json=listing(run_row(4, "e2e: https://example.org/pr/1", NOW)))
        mock_run(mocked, 4)
        run = started_run()
        driver.sync(run)
        status = driver.sync(run)
        assert status.external_id is None  # the caller has it already
        urls = [c.request.url.split("?")[0] for c in mocked.calls]
        assert urls == [self.LIST, f"{RUNS}/4", f"{RUNS}/4"]

    def test_the_display_title_may_carry_the_name(self, mocked):
        row = run_row(8, "ignored", NOW)
        row["display_title"] = "e2e: https://example.org/pr/1"
        mocked.get(self.LIST, json=listing(row))
        mock_run(mocked, 8)
        run = started_run()
        driver.sync(run)
        assert run.driver_state["run_id"] == "8"

    def test_a_name_that_does_not_match_is_never_adopted(self, mocked):
        mocked.get(self.LIST, json=listing(run_row(2, "e2e: another", NOW)))
        run = started_run()
        assert driver.sync(run) == Status(state="queued")
        assert "run_id" not in run.driver_state
        assert len(mocked.calls) == 1  # no call about a run that is not known

    def test_a_placeholder_with_no_value_renders_empty_and_pr_names_render_empty(self, mocked):
        mocked.get(self.LIST, json=listing(run_row(2, "x::", NOW)))
        mock_run(mocked, 2)
        run = started_run(match="x:{pr.url}:{inputs.nothing}")
        driver.sync(run)
        assert run.driver_state["run_id"] == "2"

    def test_without_a_name_only_a_single_candidate_is_adopted(self, mocked):
        mocked.get(self.LIST, json=listing(run_row(2, "a", NOW), run_row(3, "b", NOW)))
        run = started_run(match=None)
        assert driver.sync(run).state == "queued"
        assert "run_id" not in run.driver_state
        mocked.replace(responses.GET, self.LIST, json=listing(run_row(3, "b", NOW)))
        mock_run(mocked, 3)
        driver.sync(run)
        assert run.driver_state["run_id"] == "3"

    def test_a_run_not_seen_after_the_time_is_still_reported_as_queued_and_flagged(
        self, mocked, settings
    ):
        settings.GITHUB_WORKFLOW_MATCH_TIMEOUT_SECONDS = 120
        mocked.get(self.LIST, json=listing())
        run = started_run()
        assert driver.sync(run).state == "queued"
        assert "match_overdue" not in run.driver_state
        run.driver_state["dispatched_at"] = "2026-11-25T11:50:00Z"
        assert driver.sync(run).state == "queued"
        assert run.driver_state["match_overdue"] is True

    def test_a_rejected_listing_raises_and_adopts_nothing(self, mocked):
        mocked.get(self.LIST, status=502)
        run = started_run()
        with pytest.raises(GitHubUnavailable):
            driver.sync(run)
        mocked.replace(responses.GET, self.LIST, status=404)
        with pytest.raises(NotFound):
            driver.sync(run)

    def test_the_skew_is_configurable(self, mocked, settings):
        settings.GITHUB_WORKFLOW_MATCH_SKEW_SECONDS = 60
        mocked.get(self.LIST, json=listing())
        driver.sync(started_run())
        assert "created=%3E%3D2026-11-25T11%3A59%3A00Z" in mocked.calls[0].request.url

    def test_cancel_finds_the_run_first_and_refuses_when_there_is_none(self, mocked):
        mocked.get(self.LIST, json=listing())
        run = started_run()
        with pytest.raises(GitHubUnavailable, match="cannot be cancelled"):
            driver.cancel(run)
        mocked.replace(
            responses.GET, self.LIST, json=listing(run_row(6, "e2e: https://example.org/pr/1", NOW))
        )
        mocked.post(f"{RUNS}/6/cancel", status=202)
        driver.cancel(run)
        assert mocked.calls[-1].request.url == f"{RUNS}/6/cancel"


# ---------------------------------------------------------------- sync


# a job a runner has taken, for the tests that are not about the wait for one
RUNNING_JOB = {"name": "e2e", "status": "in_progress", "started_at": "2026-11-25T12:02:00Z"}


def known_run() -> StandIn:
    run = make_run()
    run.driver_state["run_id"] = "900"
    return run


CASES = [
    ("queued", None, "queued", None),
    ("waiting", None, "queued", None),
    ("requested", None, "queued", None),
    ("pending", None, "queued", None),
    ("in_progress", None, "in_progress", None),
    ("something_new", None, "queued", None),
    ("completed", "success", "completed", "success"),
    ("completed", "failure", "completed", "failure"),
    ("completed", "cancelled", "completed", "cancelled"),
    ("completed", "timed_out", "completed", "timed_out"),
    ("completed", "startup_failure", "completed", "failure"),
    ("completed", "action_required", "completed", "failure"),
    ("completed", "stale", "completed", "timed_out"),
    ("completed", "neutral", "completed", "success"),
    ("completed", "skipped", "completed", "cancelled"),
    ("completed", None, "completed", "failure"),
    ("completed", "never_heard_of_it", "completed", "failure"),
    # a conclusion on a run that has not completed is not reported
    ("in_progress", "success", "in_progress", None),
]


class TestSync:
    @pytest.mark.parametrize(("status", "conclusion", "state", "mapped"), CASES)
    def test_state_and_conclusion_mapping(self, mocked, status, conclusion, state, mapped):
        mock_run(mocked, status=status, conclusion=conclusion)
        mocked.get(f"{RUNS}/900/jobs", json={"jobs": [RUNNING_JOB]})
        result = driver.sync(known_run())
        assert (result.state, result.conclusion) == (state, mapped)

    def test_odd_values_are_not_trusted(self, mocked):
        mock_run(mocked, status=["completed"], conclusion={"x": 1})
        assert driver.sync(known_run()).state == "queued"

    def test_times(self, mocked):
        mock_run(
            mocked,
            status="completed",
            conclusion="success",
            run_started_at="2026-11-25T12:01:00Z",
            updated_at="2026-11-25T12:41:30Z",
        )
        done = {**RUNNING_JOB, "status": "completed", "runner_name": "mac"}
        mocked.get(f"{RUNS}/900/jobs", json={"jobs": [done]})
        result = driver.sync(known_run())
        assert result.started_at == datetime(2026, 11, 25, 12, 2, tzinfo=UTC)
        assert result.completed_at == datetime(2026, 11, 25, 12, 41, 30, tzinfo=UTC)

    def test_a_running_run_has_no_completion_time(self, mocked):
        mock_run(
            mocked,
            status="in_progress",
            run_started_at="2026-11-25T12:01:00Z",
            updated_at="2026-11-25T12:05:00Z",
        )
        mocked.get(f"{RUNS}/900/jobs", json={"jobs": [RUNNING_JOB]})
        result = driver.sync(known_run())
        assert result.started_at is not None and result.completed_at is None

    def test_a_queued_run_has_no_times_and_no_job_is_asked_for(self, mocked):
        mock_run(mocked, status="queued", run_started_at=None)
        result = driver.sync(known_run())
        assert result == Status(state="queued")
        assert len(mocked.calls) == 1

    JOBS = {
        "jobs": [
            {"name": "prepare", "steps": [{"name": "nope", "status": "completed", "number": 1}]},
            {
                "name": "e2e",
                "status": "in_progress",
                "steps": [
                    {
                        "name": "Test",
                        "status": "in_progress",
                        "conclusion": None,
                        "number": 3,
                        "started_at": "2026-11-25T12:02:00Z",
                        "completed_at": None,
                    },
                    {
                        "name": "Set up",
                        "status": "completed",
                        "conclusion": "success",
                        "number": 1,
                        "started_at": "2026-11-25T12:00:00Z",
                        "completed_at": "2026-11-25T12:00:07Z",
                    },
                    {
                        "name": "Build",
                        "status": "completed",
                        "conclusion": "skipped",
                        "number": 2,
                        "started_at": "2026-11-25T12:00:07Z",
                        "completed_at": "2026-11-25T12:00:07Z",
                    },
                    {"name": "Later", "status": "pending", "conclusion": None, "number": 4},
                    {
                        "name": "Odd",
                        "status": "completed",
                        "conclusion": "timed_out",
                        "number": 5,
                        "started_at": "2026-11-25T12:03:00Z",
                        "completed_at": "2026-11-25T12:02:00Z",
                    },
                ],
            },
        ]
    }

    def test_the_configured_jobs_steps_in_order(self, mocked):
        mock_run(mocked, status="in_progress")
        mocked.get(f"{RUNS}/900/jobs", json=self.JOBS)
        result = driver.sync(known_run())
        assert result.steps == (
            Step("Set up", "completed", "success", 7),
            Step("Build", "completed", "skipped", 0),
            Step("Test", "in_progress", None, None, datetime(2026, 11, 25, 12, 2, tzinfo=UTC)),
            Step("Later", "queued", None, None),
            Step("Odd", "completed", "failure", 0),  # a clock that ran backwards is not negative
        )
        jobs_call = mocked.calls[1].request
        assert jobs_call.url.startswith(f"{RUNS}/900/jobs?")
        assert "per_page=100" in jobs_call.url

    def test_a_job_that_is_not_there_gives_no_steps(self, mocked):
        mock_run(mocked, status="in_progress")
        mocked.get(f"{RUNS}/900/jobs", json=self.JOBS)
        run = known_run()
        run.snapshot["driver_config"]["job"] = "nothing"
        assert driver.sync(run).steps is None

    def test_a_jobs_listing_that_fails_gives_no_steps_and_not_an_error(self, mocked):
        mock_run(mocked, status="in_progress")
        mocked.get(f"{RUNS}/900/jobs", status=502)
        result = driver.sync(known_run())
        assert result.state == "in_progress" and result.steps is None
        mocked.replace(responses.GET, f"{RUNS}/900/jobs", json={"jobs": "weird"})
        assert driver.sync(known_run()).steps is None

    def test_step_names_are_untrusted_text(self, mocked):
        mock_run(mocked, status="in_progress")
        jobs = {"jobs": [{"name": "e2e", "steps": [{"name": "a\x00b\nc" + "z" * 999}]}]}
        mocked.get(f"{RUNS}/900/jobs", json=jobs)
        (step,) = driver.sync(known_run()).steps
        assert "\x00" not in step.name and "\n" not in step.name and len(step.name) <= 200

    def test_errors_propagate_so_the_caller_keeps_its_last_state(self, mocked):
        mocked.get(f"{RUNS}/900", status=404)
        with pytest.raises(NotFound):
            driver.sync(known_run())
        mocked.replace(responses.GET, f"{RUNS}/900", status=503)
        with pytest.raises(GitHubUnavailable):
            driver.sync(known_run())
        mocked.replace(responses.GET, f"{RUNS}/900", json=["no"])
        with pytest.raises(GitHubUnavailable):
            driver.sync(known_run())

    def test_the_connections_token_is_sent(self, mocked):
        mock_run(mocked, status="in_progress")
        mocked.get(f"{RUNS}/900/jobs", json={"jobs": []})
        driver.sync(known_run())
        assert {c.request.headers["Authorization"] for c in mocked.calls} == {f"Bearer {TOKEN}"}


# ---------------------------------------------------------------- cancel


class TestCancel:
    @pytest.mark.parametrize("status", [202, 409])
    def test_accepted_or_already_over_is_fine(self, mocked, status):
        mocked.post(f"{RUNS}/900/cancel", status=status)
        driver.cancel(known_run())
        (call,) = mocked.calls
        assert call.request.method == "POST"
        assert call.request.headers["Authorization"] == f"Bearer {TOKEN}"

    @pytest.mark.parametrize("status", [403, 500, 502])
    def test_anything_else_is_an_error_and_is_not_retried(self, mocked, status):
        mocked.post(f"{RUNS}/900/cancel", status=status)
        with pytest.raises(GitHubUnavailable):
            driver.cancel(known_run())
        assert len(mocked.calls) == 1

    def test_a_run_that_is_gone_is_not_found(self, mocked):
        mocked.post(f"{RUNS}/900/cancel", status=404)
        with pytest.raises(NotFound):
            driver.cancel(known_run())

    def test_cancel_uses_the_strategys_connection(self, mocked, monkeypatch):
        asked = []
        monkeypatch.setattr(
            github_workflow, "connection_token", lambda name: asked.append(name) or "tok"
        )
        mocked.post(f"{RUNS}/900/cancel", status=202)
        run = known_run()
        run.snapshot["connection"] = "beta"
        driver.cancel(run)
        assert asked == ["beta"]
        assert mocked.calls[0].request.headers["Authorization"] == "Bearer tok"


# ---------------------------------------------------------------- artifacts


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def artifact_row(artifact_id, name, size=100, **extra):
    return {
        "id": artifact_id,
        "name": name,
        "size_in_bytes": size,
        "expired": False,
        "archive_download_url": f"{BASE}/actions/artifacts/{artifact_id}/zip",
        **extra,
    }


def mock_artifacts(mocked, *rows, **kwargs):
    mocked.get(
        f"{RUNS}/900/artifacts", json={"total_count": len(rows), "artifacts": list(rows)}, **kwargs
    )


def mock_download(mocked, artifact_id, blob, *, location=SIGNED):
    mocked.get(
        f"{BASE}/actions/artifacts/{artifact_id}/zip",
        status=302,
        headers={"Location": location},
    )
    mocked.get(BLOB, body=blob)


def downloads(mocked):
    return [c for c in mocked.calls if "/zip" in c.request.url or c.request.url.startswith(BLOB)]


class TestArtifacts:
    def test_listing_skips_expired_and_asks_for_100(self, mocked):
        mock_artifacts(
            mocked,
            artifact_row(1, "a"),
            artifact_row(2, "old", expired=True),
            artifact_row(3, "b"),
            artifact_row(4, "b"),
            {"id": "x", "name": "junk"},
            "not a row",
        )
        names = driver.artifacts(known_run()).names()
        assert sorted(names) == ["a", "b"]
        assert "per_page=100" in mocked.calls[0].request.url
        assert mocked.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_the_listing_is_read_once_and_follows_pages(self, mocked):
        next_link = f'<{RUNS}/900/artifacts?per_page=100&page=2>; rel="next"'
        mocked.get(
            f"{RUNS}/900/artifacts",
            json={"artifacts": [artifact_row(1, "a")]},
            headers={"Link": next_link},
        )
        mocked.get(
            f"{RUNS}/900/artifacts?per_page=100&page=2", json={"artifacts": [artifact_row(2, "b")]}
        )
        source = driver.artifacts(known_run())
        assert sorted(source.names()) == ["a", "b"]
        source.names()
        assert len(mocked.calls) == 2

    def test_a_run_not_yet_identified_has_no_artifacts(self, mocked):
        source = driver.artifacts(make_run())
        assert source.names() == [] and source.read("a", "b", 10) is None
        assert len(mocked.calls) == 0

    def test_listing_errors_propagate(self, mocked):
        mocked.get(f"{RUNS}/900/artifacts", status=502)
        with pytest.raises(GitHubUnavailable):
            driver.artifacts(known_run()).names()

    def test_an_artifact_that_is_not_listed_is_absent_and_nothing_is_downloaded(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "a"))
        assert driver.artifacts(known_run()).read("other", "x", 10) is None
        assert downloads(mocked) == []

    def test_over_200_mb_is_refused_without_a_download(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "big", size=MAX_ARTIFACT_BYTES + 1))
        with pytest.raises(ArtifactTooLarge):
            driver.artifacts(known_run()).read("big", "x", 10)
        assert downloads(mocked) == []
        assert len(mocked.calls) == 1  # the listing only

    def test_exactly_200_mb_is_allowed(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "edge", size=MAX_ARTIFACT_BYTES))
        mock_download(mocked, 1, b"hello")
        assert driver.artifacts(known_run()).read("edge", "edge", 100) == b"hello"

    def test_the_redirect_is_followed_without_the_authorization_header(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mock_download(mocked, 1, make_zip({"result.json": "{}"}))
        assert driver.artifacts(known_run()).read("bundle", "result.json", 100) == b"{}"
        api_call = next(c for c in mocked.calls if c.request.url.endswith("/artifacts/1/zip"))
        blob_call = next(c for c in mocked.calls if c.request.url.startswith(BLOB))
        assert api_call.request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert "Authorization" not in blob_call.request.headers
        assert api_call.request.req_kwargs["stream"] is True
        assert blob_call.request.req_kwargs["timeout"] == (5, 15)

    def test_a_chain_of_redirects_never_carries_the_header(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(
            f"{BASE}/actions/artifacts/1/zip",
            status=302,
            headers={"Location": "https://one.example.net/a"},
        )
        mocked.get("https://one.example.net/a", status=302, headers={"Location": SIGNED})
        mocked.get(BLOB, body=make_zip({"m": "x"}))
        assert driver.artifacts(known_run()).read("bundle", "m", 10) == b"x"
        later = [c for c in mocked.calls if "api.github.com" not in c.request.url]
        assert len(later) == 2
        assert all("Authorization" not in c.request.headers for c in later)

    @pytest.mark.parametrize(
        "location",
        [
            "http://blob.example.net/a",
            "https://127.0.0.1/a",
            "https://localhost/a",
            "https://intranet/a",
            "https://user:pw@blob.example.net/a",
            "https://blob.example.net:8443/a",
            "https://[::1]/a",
            "ftp://blob.example.net/a",
            "",
        ],
    )
    def test_an_unsafe_redirect_is_refused_and_not_requested(self, mocked, location):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=302, headers={"Location": location})
        with pytest.raises(GitHubUnavailable):
            driver.artifacts(known_run()).read("bundle", "m", 10)
        assert len(downloads(mocked)) == 1

    def test_a_zip_member_is_read_by_exact_name(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mock_download(mocked, 1, make_zip({"result.json": "{}", "dir/report.html": "<p>"}))
        source = driver.artifacts(known_run())
        assert source.read("bundle", "dir/report.html", 100) == b"<p>"
        assert source.read("bundle", "report.html", 100) is None
        assert source.read("bundle", "../x", 100) is None

    def test_a_raw_file_is_accepted_under_its_artifact_name(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "report.html"))
        mock_download(mocked, 1, b"<p>raw</p>")
        source = driver.artifacts(known_run())
        assert source.read("report.html", "report.html", 100) == b"<p>raw</p>"
        assert source.read("report.html", "other.html", 100) is None

    def test_a_member_over_the_cap_is_too_large(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mock_download(mocked, 1, make_zip({"big.txt": "x" * 1000}))
        with pytest.raises(ArtifactTooLarge):
            driver.artifacts(known_run()).read("bundle", "big.txt", 100)

    def test_the_download_is_capped_whatever_the_listing_says(self, mocked, monkeypatch):
        monkeypatch.setattr(github_workflow, "MAX_ARTIFACT_BYTES", 500)
        mock_artifacts(mocked, artifact_row(1, "liar", size=10))
        mock_download(mocked, 1, b"x" * 5000)
        with pytest.raises(ArtifactTooLarge):
            driver.artifacts(known_run()).read("liar", "liar", 10_000)

    def test_a_declared_length_over_the_cap_stops_the_download(self, mocked, monkeypatch):
        monkeypatch.setattr(github_workflow, "MAX_ARTIFACT_BYTES", 500)
        mock_artifacts(mocked, artifact_row(1, "liar", size=10))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=302, headers={"Location": SIGNED})
        mocked.get(BLOB, body=b"x" * 600, headers={"Content-Length": "600"})
        with pytest.raises(ArtifactTooLarge):
            driver.artifacts(known_run()).read("liar", "liar", 10_000)

    def test_a_blob_is_downloaded_once_per_source(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mock_download(mocked, 1, make_zip({"a": "1", "b": "2"}))
        source = driver.artifacts(known_run())
        assert source.read("bundle", "a", 10) == b"1"
        assert source.read("bundle", "b", 10) == b"2"
        assert len([c for c in mocked.calls if c.request.url.startswith(BLOB)]) == 1

    @pytest.mark.parametrize("status", [404, 410])
    def test_a_download_that_is_gone_is_absent(self, mocked, status):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=status)
        assert driver.artifacts(known_run()).read("bundle", "m", 10) is None

    @pytest.mark.parametrize("status", [500, 403])
    def test_a_download_that_fails_is_an_error_to_retry_later(self, mocked, status):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=status)
        with pytest.raises(GitHubUnavailable):
            driver.artifacts(known_run()).read("bundle", "m", 10)

    def test_a_blob_host_that_fails_is_an_error(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=302, headers={"Location": SIGNED})
        mocked.get(BLOB, status=503)
        with pytest.raises(GitHubUnavailable):
            driver.artifacts(known_run()).read("bundle", "m", 10)

    def test_the_download_address_is_built_from_the_id_not_taken_from_the_listing(self, mocked):
        row = artifact_row(1, "bundle", archive_download_url="https://evil.example/zip")
        mock_artifacts(mocked, row)
        mock_download(mocked, 1, make_zip({"m": "x"}))
        assert driver.artifacts(known_run()).read("bundle", "m", 10) == b"x"
        assert not any("evil.example" in c.request.url for c in mocked.calls)

    def test_the_source_is_an_artifact_source_for_the_adapters(self, mocked):
        mock_artifacts(mocked)
        source = driver.artifacts(known_run())
        assert hasattr(source, "names") and hasattr(source, "read")
        assert TOKEN not in repr(source)


# ---------------------------------------------------------------- logs


class TestNoSecrets:
    def test_the_token_and_the_signed_address_are_never_logged_or_raised(self, mocked, caplog):
        caplog.set_level(logging.DEBUG)
        mocked.post(dispatch_url(), json={"workflow_run_id": 900})
        mocked.get(f"{RUNS}/900", json={"status": "completed", "conclusion": "success"})
        mocked.get(f"{RUNS}/900/jobs", json={"jobs": []})
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mock_download(mocked, 1, make_zip({"m": "x"}))
        mocked.post(f"{RUNS}/900/cancel", status=409)
        run = make_run()
        driver.start(run, {"target": "t"})
        driver.sync(run)
        driver.artifacts(run).read("bundle", "m", 10)
        driver.cancel(run)
        assert "github" in caplog.text
        for secret in (TOKEN, "PRESIGNEDSECRET", "Bearer", "sig="):
            assert secret not in caplog.text

    def test_a_failure_raised_from_a_download_names_neither(self, mocked):
        mock_artifacts(mocked, artifact_row(1, "bundle"))
        mocked.get(f"{BASE}/actions/artifacts/1/zip", status=302, headers={"Location": SIGNED})
        mocked.get(BLOB, status=503)
        with pytest.raises(GitHubUnavailable) as error:
            driver.artifacts(known_run()).read("bundle", "m", 10)
        assert TOKEN not in str(error.value) and "PRESIGNEDSECRET" not in str(error.value)

    def test_a_refusal_never_includes_the_token(self, mocked, caplog):
        caplog.set_level(logging.DEBUG)
        mocked.post(dispatch_url(), status=401, json={"message": "Bad credentials"})
        failure = driver.start(make_run(), {}).failure
        assert TOKEN not in failure and TOKEN not in caplog.text


# ---------------------------------------------------------------- acceptance test 3, driver half

CONFIG = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ permission = "write" }]
root = "example-org/demo"
base_branch = "main"
discover = "none"

[projects.demo.strategies.check]
label = "Check"
summary = "Runs a workflow."
runs_on = "Somewhere"
typical_minutes = [1, 5]
max_per_user = 3
driver = "github_workflow"
connection = "main"
result = "osaid_review_result"
repo = "example-org/runner"
workflow = "e2e.yml"
ref = "main"
job = "e2e"
match_run_name = "e2e: {inputs.target} {inputs.mode}"

[projects.demo.strategies.check.pr_inputs]
root = { target = "{pr.url}" }

[[projects.demo.strategies.check.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 500

[[projects.demo.strategies.check.fields]]
input = "mode"
label = "Mode"
type = "choice"
default = "fast"
choices = [{ value = "fast", label = "Fast" }, { value = "slow", label = "Slow" }]

[[projects.demo.strategies.check.fields]]
input = "verbose"
label = "Verbose"
type = "bool"
default = false
"""
)


def test_a_test_configs_strategy_dispatches_follows_and_collects_a_result(mocked):
    with use_registry(CONFIG) as registry:
        strategy = registry.project("demo").strategy("check")
    (runner,) = strategy.runners  # written in the strategy's own table: its one runner
    driver_config = {
        key: runner.options[key] for key in driver.config_keys if key in runner.options
    }
    run = StandIn(
        {
            "driver_config": driver_config,
            "connection": runner.connection,
            "result": strategy.result,
        }
    )
    assert runner.driver == "github_workflow" and strategy.result == "osaid_review_result"
    assert (runner.key, runner.label) == ("default", "GitHub Actions")
    inputs = {
        "target": "https://github.com/example-org/demo/pull/3",
        "notes": "look at the thing",
        "mode": "slow",
        "verbose": "false",
    }

    # dispatch: GitHub answers 204, so the run is found by its name
    mocked.post(dispatch_url(), status=204)
    assert driver.start(run, inputs).ok
    assert body_of(mocked.calls[0])["inputs"] == inputs

    name = "e2e: https://github.com/example-org/demo/pull/3 slow"
    mocked.get(
        f"{BASE}/actions/workflows/e2e.yml/runs",
        json=listing(run_row(900, name, NOW + timedelta(seconds=2))),
    )
    mocked.get(
        f"{RUNS}/900",
        json={"status": "in_progress", "run_started_at": "2026-11-25T12:00:05Z"},
    )
    mocked.get(
        f"{RUNS}/900",
        json={"status": "completed", "conclusion": "success", "updated_at": "2026-11-25T12:20:00Z"},
    )
    mocked.get(
        f"{RUNS}/900/jobs",
        json={"jobs": [{**RUNNING_JOB, "steps": [{"name": "Test", "status": "in_progress"}]}]},
    )
    mocked.get(
        f"{RUNS}/900/jobs",
        json={
            "jobs": [
                {
                    "name": "e2e",
                    "status": "completed",
                    "runner_name": "mac",
                    "steps": [
                        {
                            "name": "Test",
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
    first = driver.sync(run)
    assert (first.state, first.external_id) == ("in_progress", "900")
    assert first.steps == (Step("Test", "in_progress"),)
    last = driver.sync(run)
    assert (last.state, last.conclusion) == ("completed", "success")
    assert last.steps == (Step("Test", "completed", "success", 1140),)

    # collect: a synthetic `osaid-review-result` artifact through the adapter
    sha = "9a1c0e5b7d3f4826a0b1c2d3e4f5061728394a5b"
    result_json = {
        "schema": 1,
        "verdict": "works",
        "summary": "Everything behaved.",
        "report": "report.html",
        "tested": [{"repo": "example-org/demo", "sha": sha}],
    }
    blob = make_zip({"result.json": json.dumps(result_json), "report.html": "<p>report</p>"})
    mock_artifacts(mocked, artifact_row(7, "osaid-review-result"), artifact_row(8, "other"))
    mock_download(mocked, 7, blob)
    source = driver.artifacts(run)
    assert "osaid-review-result" in source.names()
    result = adapters.get_adapter(strategy.result).collect(source, run)
    assert result.verdict == "works" and result.summary == "Everything behaved."
    assert result.report == b"<p>report</p>"
    assert result.tested == [{"repo": "example-org/demo", "sha": sha}]
    assert result.problems == ()
    # nothing but the run's own connection token was ever sent to GitHub
    api_calls = [c for c in mocked.calls if c.request.url.startswith(API)]
    assert {c.request.headers["Authorization"] for c in api_calls} == {f"Bearer {TOKEN}"}


# ---- the wait for a runner is never a run's or a step's time


def queued_job(**fields) -> dict:
    """A job no runner has taken: GitHub gives it a `started_at` all the same."""
    return {
        "name": "e2e / e2e",
        "status": "queued",
        "started_at": "2026-12-28T22:30:20Z",
        "steps": [],
        **fields,
    }


BUILD = "Build, install, launch, smoke (trio-test-e2e)"
TAKEN_JOB = queued_job(
    status="in_progress",
    started_at="2026-12-29T01:26:07Z",
    runner_name="vm2-2120",
    steps=[
        {
            "number": 1,
            "name": "Set up job",
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-12-29T01:26:08Z",
            "completed_at": "2026-12-29T01:26:10Z",
        },
        {
            "number": 8,
            "name": BUILD,
            "status": "in_progress",
            "started_at": "2026-12-29T01:26:17Z",
        },
    ],
)


def synced_with(mocked, jobs, status="in_progress", **fields) -> Status:
    mock_run(mocked, status=status, run_started_at="2026-12-28T22:30:18Z", **fields)
    mocked.get(f"{RUNS}/900/jobs", json={"jobs": jobs})
    return driver.sync(known_run())


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


class TestWaitingForARunner:
    def test_a_run_whose_jobs_are_all_queued_is_queued(self, mocked):
        result = synced_with(mocked, [queued_job()])
        assert (result.state, result.started_at, result.not_started) == ("queued", None, True)
        assert result.steps == ()

    def test_it_started_when_the_runner_took_the_job(self, mocked):
        result = synced_with(mocked, [TAKEN_JOB])
        assert result.state == "in_progress"
        assert result.started_at == at("2026-12-29T01:26:07Z")
        assert result.steps[-1].started_at == at("2026-12-29T01:26:17Z")

    def test_a_quicker_job_does_not_start_the_configured_one(self, mocked):
        prepare = {
            "name": "prepare",
            "status": "completed",
            "conclusion": "success",
            "runner_name": "ubuntu",
            "started_at": "2026-12-28T22:30:25Z",
        }
        assert synced_with(mocked, [prepare, queued_job()]).state == "queued"
        mocked.reset()
        result = synced_with(mocked, [prepare, TAKEN_JOB])
        assert result.started_at == at("2026-12-29T01:26:07Z")

    def test_without_the_configured_job_the_earliest_that_ran_counts(self, mocked):
        jobs = [
            {"name": "b", "status": "in_progress", "started_at": "2026-12-28T23:00:00Z"},
            {"name": "a", "status": "in_progress", "started_at": "2026-12-28T22:45:00Z"},
            queued_job(name="c"),
        ]
        assert synced_with(mocked, jobs).started_at == at("2026-12-28T22:45:00Z")

    def test_cancelled_before_any_runner_took_it_has_no_start(self, mocked):
        job = queued_job(status="completed", conclusion="cancelled", runner_name="")
        result = synced_with(mocked, [job], status="completed", conclusion="cancelled")
        assert (result.state, result.started_at, result.not_started) == ("completed", None, True)

    def test_a_job_kept_from_an_earlier_attempt_does_not_date_this_one(self, mocked):
        old = {**TAKEN_JOB, "status": "completed", "started_at": "2026-12-28T20:00:00Z"}
        later = {"name": "report", "status": "in_progress", "started_at": "2026-12-28T22:31:00Z"}
        assert synced_with(mocked, [old, later]).started_at == at("2026-12-28T22:31:00Z")

    def test_jobs_that_cannot_be_read_leave_the_start_unknown(self, mocked):
        mock_run(mocked, status="in_progress", run_started_at="2026-12-28T22:30:18Z")
        mocked.get(f"{RUNS}/900/jobs", status=500)
        result = driver.sync(known_run())
        assert (result.state, result.started_at, result.not_started) == ("in_progress", None, False)
