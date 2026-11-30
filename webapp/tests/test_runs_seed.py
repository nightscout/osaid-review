"""The demo data: a run in every state and verdict, held where it is, and seeded only once."""

import pytest
from django.core.files.storage import default_storage
from django.core.management import call_command

from osaid_review.localmode import LIVE_READ
from runs import execution
from runs.models import TestRun
from tests.pulls_helpers import body, shipped_gateway


@pytest.fixture
def seeded(local_mode, use_gateway):
    use_gateway(shipped_gateway())
    call_command("seed_demo")
    return {run.driver_state["seeded"]: run for run in TestRun.objects.all()}


def test_seed_demo_twice_makes_each_run_once(local_mode, use_gateway):
    use_gateway(shipped_gateway())
    call_command("seed_demo")
    first = sorted(TestRun.objects.values_list("pk", "driver_state__seeded"))
    call_command("seed_demo")
    assert sorted(TestRun.objects.values_list("pk", "driver_state__seeded")) == first
    assert len(first) == len({key for _, key in first}) >= 14


def test_no_demo_runs_where_the_github_data_is_real(local_mode, use_gateway, capsys):
    # The demo runs are the stand-in's, on invented pull requests: offline only
    use_gateway(shipped_gateway())
    local_mode(LIVE_READ)
    call_command("seed_demo")
    assert not TestRun.objects.exists()
    assert "No demo runs" in capsys.readouterr().out


def test_every_state_and_verdict_is_there(seeded):
    def shape(run):
        return (run.state, run.conclusion, run.verdict, run.results_state)

    assert shape(seeded["works"]) == ("completed", "success", "works", "stored")
    assert shape(seeded["inconclusive"]) == ("completed", "success", "inconclusive", "stored")
    assert shape(seeded["broken-newer-commits"]) == ("completed", "success", "broken", "stored")
    assert shape(seeded["no-verdict"]) == ("completed", "success", "", "stored")
    assert shape(seeded["failed"])[:2] == ("completed", "failure")
    assert shape(seeded["cancelled"])[:2] == ("completed", "cancelled")
    assert seeded["cancelled"].cancelled_by_login == "example-dev"
    assert seeded["cancelled"].cancelled_at is not None
    assert seeded["could-not-start"].state == "start_failed"
    assert "422" in seeded["could-not-start"].failure_reason
    assert seeded["starting"].state == "starting"
    assert seeded["queued"].state == "queued"
    assert seeded["running"].state == "in_progress" and seeded["running"].steps
    assert seeded["results-missing"].results_state == "missing"
    assert seeded["report-too-large"].results_state == "too_large"
    assert seeded["report-only"].verdict == "" and "verdict" not in seeded["report-only"].provides
    assert seeded["browser-running"].state == "in_progress"
    assert not seeded["browser-running"].capabilities
    assert seeded["browser-works"].verdict == "works" and seeded["browser-works"].comment
    assert seeded["retired-smoke"].provides == {"report"}
    assert seeded["retired-smoke"].capabilities == frozenset()


def test_the_results_come_from_the_real_adapter_and_the_fixtures(seeded):
    works = seeded["works"]
    assert works.summary.startswith("The Live Activity shows the name of the active override")
    assert works.comment.startswith("### ") and works.tested[0]["sha"] == "9a1c0e5b7d"
    assert works.report_key == f"reports/{works.pk}/report.html"
    with default_storage.open(works.report_key) as report:
        assert b"<html" in report.read().lower()
    # the same commit for the works run; a newer one for the other
    from runs.results import tested_commit

    assert tested_commit(works).same is True
    assert tested_commit(seeded["broken-newer-commits"]).same is False


def test_times_are_spread_over_the_last_week_and_people_are_the_local_ones(seeded):
    from datetime import timedelta

    from django.utils import timezone

    ages = [timezone.now() - run.created_at for run in seeded.values()]
    assert min(ages) < timedelta(hours=1) and timedelta(days=4) < max(ages) < timedelta(days=8)
    assert {run.requested_login for run in seeded.values()} == {"example-dev", "sample-contributor"}
    assert {run.repo for run in seeded.values()} == {
        "nightscout/Trio",
        "jwoglom/TandemKit",
        "loopandlearn/OmnipodKit",
        # The invented strategies' runs sit on that project's own pull request
        "nightscout/nocturne",
    }
    took = seeded["works"].took_seconds
    assert took == 52 * 60


def test_every_run_page_opens(seeded, local_client):
    for run in seeded.values():
        response = local_client.get(run.path)
        assert response.status_code == 200, run.driver_state["seeded"]
    assert local_client.get("/runs/").status_code == 200


def test_seeded_runs_stay_where_they_are_until_moved(seeded, local_client):
    running = seeded["running"]
    for _ in range(2):
        local_client.get(running.path)
        TestRun.objects.filter(pk=running.pk).update(synced_at=None)
    running.refresh_from_db()
    assert running.state == "in_progress"
    assert [s["state"] for s in running.steps][:4] == [
        "completed",
        "completed",
        "completed",
        "in_progress",
    ]
    # advance_run still moves a held run, by one step
    execution.advance(running)
    running.refresh_from_db()
    assert [s["state"] for s in running.steps][3:5] == ["completed", "in_progress"]
    queued = seeded["queued"]
    execution.advance(queued)
    queued.refresh_from_db()
    assert queued.state == "in_progress"


def test_the_retired_runs_say_so_on_the_list(seeded, local_client):
    html = body(local_client.get("/runs/"))
    # the invented strategies (a second kind, a smoke test, a comparison) are not in the config
    assert html.count('<span class="tag">retired</span>') == 6


def test_the_demo_leaves_room_to_start_a_test(seeded, local_client, settings):
    """No run still going may use this computer, which takes one test at a time, or nothing
    could be started on it from the demo."""
    from runs import limits

    settings.LOCAL_RUNS = True
    assert limits.on_this_computer() == ()
    for runner in ("actions", "local"):
        url = (
            f"/pr/nightscout/Trio/9001/testing/new/?project=trio&strategy=simulator&runner={runner}"
        )
        html = body(local_client.get(url))
        assert "Review and start" in html and 'btn" disabled' not in html
        assert "This computer is free" in html and "Busy:" not in html
