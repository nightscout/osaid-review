"""Following a run (milestone 6): sync and its limits, the status address, the progress on the page,
cancelling. Results are in test_runs_results.py."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from adapters.base import Result
from drivers.base import Status, Step
from github import GitHubUnavailable
from runs import sync
from runs.models import AuditEvent, TestRun
from tests.follow_helpers import make_pull, make_run, scripted, snapshot, synced
from tests.pulls_helpers import body, post


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


# ---------------------------------------------------------------- the limits


def test_a_run_page_asks_the_driver_only_when_the_saved_answer_is_older_than_4_seconds(
    client, me, fake_pair
):
    driver, _ = fake_pair
    run = synced(make_run(me, state="queued"), 2)
    client.get(run.path)
    assert driver.count("sync") == 0
    synced(run, 5)
    client.get(run.path)
    assert driver.count("sync") == 1
    client.get(run.path)  # the answer was just saved
    assert driver.count("sync") == 1


def test_a_run_never_asked_is_asked(client, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me, state="queued")
    assert run.synced_at is None
    client.get(run.path)
    assert driver.count("sync") == 1


def test_a_finished_run_is_never_asked(client, me, fake_pair):
    driver, _ = fake_pair
    run = synced(make_run(me, state="completed", conclusion="failure"), 3600)
    client.get(run.path)
    assert driver.count("sync") == 0


def test_a_run_not_yet_handed_to_its_driver_is_not_asked(client, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me, state="starting")
    client.get(run.path)
    assert driver.count("sync") == 0


def test_lists_check_active_runs_older_than_60_seconds(client, me, fake_pair):
    driver, _ = fake_pair
    fresh = synced(make_run(me, make_pull(number=9101)), 30)
    old = synced(make_run(me, make_pull(number=9102)), 90)
    client.get("/runs/")
    assert [call[1] for call in driver.calls if call[0] == "sync"] == [old.pk]
    assert fresh.pk != old.pk


def test_a_list_checks_at_most_ten_runs_per_request(client, me, fake_pair, settings):
    driver, _ = fake_pair
    for number in range(9100, 9100 + 14):
        synced(make_run(me, make_pull(number=number)), 120)
    client.get("/runs/")
    assert driver.count("sync") == settings.RUN_LIST_SYNC_MAX == 10
    # the pull request lists and pages draw the same few: one budget per request
    settings.RUN_LIST_SYNC_MAX = 3
    for run in TestRun.objects.all():
        synced(run, 120)
    driver.calls.clear()
    client.get("/runs/")
    assert driver.count("sync") == 3


def test_the_pull_request_page_and_list_check_stale_runs_too(client, me, fake_pair):
    driver, _ = fake_pair
    run = synced(make_run(me), 120)
    client.get("/pr/nightscout/Trio/9001/")
    assert driver.count("sync") == 1
    synced(run, 120)
    client.get("/?project=trio")
    assert driver.count("sync") == 2


# ---------------------------------------------------------------- what is kept


def test_what_the_driver_says_is_saved(client, me, fake_pair):
    driver, _ = fake_pair
    began = datetime(2026, 11, 25, 12, 0, 5, tzinfo=UTC)
    driver.status = Status(
        state="in_progress",
        steps=(Step("Build", "completed", "success", 61), Step("Test", "in_progress")),
        started_at=began,
    )
    run = make_run(me)
    client.get(run.path)
    run.refresh_from_db()
    assert (run.state, run.conclusion, run.started_at, run.completed_at) == (
        "in_progress",
        "",
        began,
        None,
    )
    assert run.steps == [
        {"name": "Build", "state": "completed", "conclusion": "success", "seconds": 61},
        {"name": "Test", "state": "in_progress", "conclusion": None, "seconds": None},
    ]
    assert run.synced_at is not None
    ended = began + timedelta(minutes=20)
    driver.status = Status(state="completed", conclusion="failure", completed_at=ended)
    synced(run, 60)
    client.get(run.path)
    run.refresh_from_db()
    assert (run.state, run.conclusion, run.completed_at) == ("completed", "failure", ended)
    assert run.steps and run.started_at == began  # a driver that says nothing of steps keeps them


def test_a_run_a_driver_found_without_details_gets_its_identity_saved(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(
        state="in_progress",
        external_id="900",
        external_url="https://github.com/example-org/runner/actions/runs/900",
    )
    run = make_run(me)
    assert run.external_id == "" and run.external_url == ""
    client.get(run.path)
    run.refresh_from_db()
    assert run.external_id == "900"
    assert run.external_url.endswith("/runs/900")
    assert "Full log" in body(client.get(run.path))


# ---------------------------------------------------------------- a driver that cannot answer


def test_a_driver_error_keeps_the_saved_state_and_the_page_says_so(client, me, fake_pair, caplog):
    driver, _ = fake_pair
    driver.error = GitHubUnavailable("secret-ish detail")
    run = make_run(me, state="in_progress", steps=[{"name": "Build", "state": "in_progress"}])
    response = client.get(run.path)
    assert response.status_code == 200
    html = body(response)
    assert "Could not check just now" in html and "data-failed hidden" not in html
    assert "secret-ish detail" not in html  # the person is told plainly, never the message
    run.refresh_from_db()
    assert run.state == "in_progress" and run.synced_at is None
    driver.calls.clear()
    client.get(run.path)  # a failed check is not repeated at once, whatever polls
    assert driver.count("sync") == 0
    status = client.get(f"/runs/{run.pk}/status.json").json()
    assert status["could_not_check"] is True and status["state"] == "in_progress"


def test_a_check_that_works_again_clears_the_notice(client, me, fake_pair):
    driver, _ = fake_pair
    driver.error = GitHubUnavailable("down")
    run = make_run(me, state="queued")
    client.get(run.path)
    assert sync.check_failed(run)
    from django.core.cache import cache

    cache.clear()
    driver.error = None
    driver.status = Status(state="in_progress")
    html = body(client.get(run.path))
    assert "data-failed hidden" in html and not sync.check_failed(run)


def test_a_run_github_has_not_shown_stays_queued_with_a_warning(client, me, fake_pair):
    driver, _ = fake_pair

    def overdue(run):
        run.driver_state["match_overdue"] = True

    driver.mutate = overdue
    driver.status = Status(state="queued")
    run = make_run(me, state="queued")
    html = body(client.get(run.path))
    assert (
        "GitHub has not shown this run yet. It may not have started; "
        "check the strategy&#x27;s Actions page." in html
    )
    assert "data-overdue hidden" not in html
    run.refresh_from_db()
    assert run.state == "queued" and run.driver_state["match_overdue"] is True
    assert driver.count("sync") == 1
    assert [
        c for c in driver.calls if c[0] not in ("sync", "artifacts")
    ] == []  # no start, no cancel
    assert run.failure_reason == ""
    assert client.get(f"/runs/{run.pk}/status.json").json()["overdue"] is True


def test_the_warning_is_absent_for_a_run_that_has_been_found(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress")
    run = make_run(me, state="queued", driver_state={"match_overdue": True})
    assert "data-overdue hidden" in body(client.get(run.path))  # it is running: not overdue


# ---------------------------------------------------------------- status.json


def test_status_json_has_what_the_page_needs(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(
        state="in_progress",
        steps=(
            Step("Validate inputs", "completed", "success", 4),
            Step("<b>Build</b>", "completed", "success", 1060),
            Step("Test", "in_progress", started_at=timezone.now() - timedelta(seconds=75)),
            Step("Upload", "queued"),
        ),
        started_at=timezone.now() - timedelta(minutes=22),
    )
    run = make_run(me)
    response = client.get(f"/runs/{run.pk}/status.json")
    assert response.status_code == 200 and response["Content-Type"] == "application/json"
    assert "no-store" in response["Cache-Control"]
    data = response.json()
    assert data["state"] == "in_progress" and data["state_label"] == "Running"
    assert data["active"] is True and data["done"] is False and data["conclusion"] == ""
    assert [(s["name"], s["state"], s["time"]) for s in data["steps"][:2]] == [
        ("Validate inputs", "completed", "0:04"),
        ("<b>Build</b>", "completed", "17:40"),
    ]
    assert data["steps"][2]["mark"] == "▸" and data["steps"][2]["time"] in ("1:15", "1:16")
    assert data["steps"][3]["time"] == ""
    assert data["checked_seconds_ago"] == 0 and data["checked"] == "Checked 0 seconds ago."
    assert data["could_not_check"] is False
    # it syncs when stale and not before
    assert driver.count("sync") == 1
    client.get(f"/runs/{run.pk}/status.json")
    assert driver.count("sync") == 1
    # the page asks every 5 seconds, and each of those asks finds the saved answer old enough
    synced(run, 4.5)
    client.get(f"/runs/{run.pk}/status.json")
    assert driver.count("sync") == 2


def test_status_json_says_done_when_the_run_has_ended(client, me, fake_pair):
    driver, adapter = fake_pair
    driver.status = Status(state="completed", conclusion="success")
    adapter.result = Result(verdict="works", summary="Fine.")
    run = make_run(me)
    data = client.get(f"/runs/{run.pk}/status.json").json()
    assert data["done"] is True and data["active"] is False
    assert data["state"] == "completed" and data["conclusion"] == "success"
    run.refresh_from_db()
    assert run.verdict == "works"  # the request that noticed also collected


def test_status_json_is_behind_the_gate(client, gateway, django_user_model, fake_pair):
    run = make_run(django_user_model.objects.create(username="someone"))
    path = f"/runs/{run.pk}/status.json"
    assert client.get(path).status_code == 302  # not signed in: to sign in
    outsider = django_user_model.objects.create(username="nobody-knows")
    client.force_login(outsider)
    assert client.get(path).status_code == 403  # passes no project's rule
    for other in (f"/runs/{run.pk}/", f"/runs/{run.pk}/report", "/runs/"):
        client.force_login(outsider)  # a refusal signs the person out
        assert client.get(other).status_code == 403
    client.force_login(outsider)
    assert client.post(f"/runs/{run.pk}/cancel/").status_code == 403


def test_status_json_for_a_run_that_is_not_there_is_404(client, me):
    assert client.get("/runs/999/status.json").status_code == 404


def test_status_json_takes_get_only(client, me, fake_pair):
    run = make_run(me)
    assert client.post(f"/runs/{run.pk}/status.json").status_code == 405


# ---------------------------------------------------------------- the page


def test_an_active_run_page_polls_and_a_finished_one_does_not(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress")
    run = make_run(me)
    html = body(client.get(run.path))
    assert f'data-run-poll="/runs/{run.pk}/status.json"' in html
    assert 'data-run-state="in_progress"' in html
    assert (
        "Checked 0 seconds ago." in html and "This page updates itself; you can close it." in html
    )
    ended = make_run(me, make_pull(number=9150), state="completed", conclusion="failure")
    assert "data-run-poll" not in body(client.get(ended.path))
    assert "app.js" in html  # the script that follows it


def test_the_timeline_marks_done_current_and_pending(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(
        state="in_progress",
        steps=(
            Step("Validate inputs", "completed", "success", 4),
            Step("Agent", "in_progress"),
            Step("Upload", "queued"),
        ),
        started_at=timezone.now() - timedelta(minutes=5),
    )
    run = make_run(me)
    html = body(client.get(run.path))
    assert "✓" in html and "▸" in html and "·" in html
    assert "0:04" in html
    assert 'class="step step-completed step-success"' in html
    assert 'class="step step-in_progress"' in html and 'class="step step-queued"' in html


def test_a_queued_run_says_it_waits_instead_of_listing_steps(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="queued", steps=(Step("Build", "queued"),))
    run = make_run(me)
    TestRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(minutes=6))
    html = body(client.get(run.path))
    assert "Waiting for a free machine · 6 minutes" in html
    assert "data-steps hidden" in html or "data-steps" not in html
    assert "step-name" not in html


def test_a_strategy_that_reports_no_steps_gets_elapsed_against_the_usual(client, me):
    with scripted(driver_capabilities=()) as (driver, _):
        driver.status = Status(
            state="in_progress",
            steps=(Step("Build", "in_progress"),),  # a driver that has none says none
            started_at=timezone.now() - timedelta(minutes=6, seconds=10),
        )
        run = make_run(
            me,
            strategy_snapshot={
                **snapshot(capabilities=[]),
                "typical_minutes": [10, 20],
            },
        )
        html = body(client.get(run.path))
    assert "Running 6 minutes · usually 10 to 20 minutes" in html
    assert "This strategy does not report individual steps." in html
    assert "step-name" not in html and 'class="steps"' not in html
    assert "Cancel run" not in html


# ---------------------------------------------------------------- cancel


def cancel_post(client, run, **extra):
    return post(client, f"/runs/{run.pk}/cancel/", **extra)


def test_cancel_is_offered_only_to_the_person_who_started_a_run_that_can_be_stopped(
    client, me, fake_pair, django_user_model
):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress")
    mine = make_run(me)
    html = body(client.get(mine.path))
    assert f'action="/runs/{mine.pk}/cancel/"' in html and "Cancel run" in html
    assert "Stop this test? What it has done so far is discarded." in html
    assert 'name="csrfmiddlewaretoken"' in html
    other = django_user_model.objects.create(username="colleague")
    theirs = make_run(other, make_pull(number=9151))
    assert "Cancel run" not in body(client.get(theirs.path))
    done = make_run(me, make_pull(number=9152), state="completed", conclusion="success")
    assert "Cancel run" not in body(client.get(done.path))


def test_cancel_is_hidden_when_the_strategy_cannot_cancel(client, me):
    with scripted(driver_capabilities=("steps",)) as (driver, _):
        driver.status = Status(state="in_progress")
        run = make_run(
            me,
            strategy_snapshot=snapshot(capabilities=["steps"]),
        )
        html = body(client.get(run.path))
        assert "Cancel run" not in html
        assert cancel_post(client, run).status_code == 409
        assert driver.count("cancel") == 0


def test_cancel_stops_the_run_and_is_recorded(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress")
    run = make_run(me)
    response = cancel_post(client, run)
    assert response.status_code == 302 and response["Location"] == run.path
    assert driver.count("cancel") == 1
    run.refresh_from_db()
    assert run.cancelled_by_login == "someone" and run.cancelled_at is not None
    event = AuditEvent.objects.get(action="cancel")
    assert (event.login, event.run_id, event.project_key, event.strategy_key) == (
        "someone",
        run.pk,
        "trio",
        "simulator",
    )
    assert event.at is not None and (event.repo, event.number) == (run.repo, run.number)
    assert event.pull_id == run.pull_id  # linked to the pull request


def test_cancel_shows_cancelled_where_the_backend_says_so(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress")
    run = make_run(me, state="in_progress")
    cancel_post(client, run)
    driver.status = Status(state="completed", conclusion="cancelled")
    synced(run, 60)
    page = body(client.get(run.path))
    assert ">Cancelled<" in page and "Cancelled by someone." in page
    assert "Cancel run" not in page


def test_cancel_is_post_only_with_csrf(client, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me)
    assert client.get(f"/runs/{run.pk}/cancel/").status_code == 405
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    strict.force_login(me)
    assert strict.post(f"/runs/{run.pk}/cancel/").status_code == 403
    assert driver.count("cancel") == 0 and not AuditEvent.objects.filter(action="cancel")


def test_only_the_requester_may_cancel(client, me, fake_pair, django_user_model):
    driver, _ = fake_pair
    other = django_user_model.objects.create(username="colleague")
    theirs = make_run(other)
    assert cancel_post(client, theirs).status_code == 403
    assert driver.count("cancel") == 0 and not AuditEvent.objects.filter(action="cancel")


def test_the_requester_must_still_pass_the_projects_rule(
    client, gateway, use_registry, django_user_model, fake_pair
):
    """Plan section 8, requirement 2: starting in project A is no right to cancel in project B."""
    from tests.pulls_helpers import WITH_SECOND_STRATEGY

    use_registry(WITH_SECOND_STRATEGY)
    user = django_user_model.objects.create(username="someone")  # passes trio's rule, not loop's
    client.force_login(user)
    driver, _ = fake_pair
    in_other_project = make_run(
        user,
        make_pull("loopandlearn/OmnipodKit", 9005),
        project_key="loop",
        strategy_key="check",
        strategy_snapshot=snapshot(project_name="Loop"),
    )
    response = cancel_post(client, in_other_project)
    assert response.status_code == 403
    assert driver.count("cancel") == 0
    in_own = make_run(user, make_pull(number=9160))
    driver.status = Status(state="in_progress")
    assert cancel_post(client, in_own).status_code == 302
    assert driver.count("cancel") == 1
    assert AuditEvent.objects.filter(action="cancel").count() == 1  # only the one that ran


def test_a_run_of_a_removed_project_cannot_be_cancelled(
    client, gateway, django_user_model, fake_pair
):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    run = make_run(user, project_key="gone", strategy_key="gone")
    assert cancel_post(client, run).status_code == 403


def test_a_cancel_the_backend_refuses_leaves_the_run_going_and_says_so(client, me, fake_pair):
    driver, _ = fake_pair
    driver.cancel_error = GitHubUnavailable("nope")
    driver.status = Status(state="in_progress")
    run = make_run(me, state="in_progress")
    response = cancel_post(client, run)
    assert response.status_code == 502
    assert "could not be sent. It is still running" in body(response)
    run.refresh_from_db()
    assert run.cancelled_by_login == "" and run.state == "in_progress"
    assert AuditEvent.objects.filter(action="cancel").count() == 1  # the attempt is on record


def test_cancelling_a_run_that_already_ended_changes_nothing(client, me, fake_pair):
    driver, _ = fake_pair
    run = make_run(me, state="completed", conclusion="success")
    assert cancel_post(client, run).status_code == 302
    assert driver.count("cancel") == 0 and not AuditEvent.objects.filter(action="cancel")


def test_the_json_never_carries_a_secret(client, me, fake_pair):
    run = make_run(me, driver_state={"token": "ghp_SECRET"})
    assert "ghp_SECRET" not in json.dumps(client.get(f"/runs/{run.pk}/status.json").json())
    assert "ghp_SECRET" not in body(client.get(run.path))


# ---------------------------------------------------------------- the wait is not run time


def test_a_long_wait_for_a_runner_is_on_neither_the_step_nor_the_run(
    client, me, fake_pair, monkeypatch
):
    driver, _ = fake_pair
    checked = datetime(2026, 12, 29, 1, 28, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: checked)
    build = "Build, install, launch, smoke (trio-test-e2e)"
    driver.status = Status(
        state="in_progress",
        steps=(
            Step("Set up job", "completed", "success", 2),
            Step(build, "in_progress", started_at=datetime(2026, 12, 29, 1, 26, 17, tzinfo=UTC)),
        ),
        started_at=datetime(2026, 12, 29, 1, 26, 7, tzinfo=UTC),
    )
    run = make_run(me)
    data = client.get(f"/runs/{run.pk}/status.json").json()
    assert data["steps"][1]["time"] == "1:43"
    assert data["line"].startswith("Running 1 minute")


def test_a_start_saved_while_the_run_still_waited_is_taken_back(client, me, fake_pair):
    driver, _ = fake_pair
    asked = datetime(2026, 12, 28, 22, 30, 18, tzinfo=UTC)
    run = make_run(me, state="in_progress", started_at=asked)
    driver.status = Status(state="queued", steps=())
    client.get(run.path)
    run.refresh_from_db()
    assert (run.state, run.started_at, run.steps) == ("queued", None, [])
    driver.status = Status(state="completed", conclusion="cancelled", not_started=True)
    TestRun.objects.filter(pk=run.pk).update(started_at=asked)
    synced(run, 60)
    client.get(run.path)
    run.refresh_from_db()
    assert (run.state, run.started_at, run.took_seconds) == ("completed", None, None)


def test_without_its_own_start_a_running_step_shows_no_time(client, me, fake_pair):
    driver, _ = fake_pair
    driver.status = Status(state="in_progress", steps=(Step("Build", "in_progress"),))
    run = make_run(me)
    TestRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(hours=3))
    data = client.get(f"/runs/{run.pk}/status.json").json()
    assert data["steps"][0]["time"] == ""
    assert data["line"] == "Running" or data["line"].startswith("Running · usually")
