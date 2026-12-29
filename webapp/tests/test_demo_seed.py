"""The offline demo shows every state: what `seed_demo` writes with the demo pull requests."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from autofill.models import Autofill
from github.fixtures import FixtureGateway
from hometabs.models import ProjectChoiceForYours, TabRepos, TabSettings
from osaid_review.localmode import LIVE_READ
from pulls.models import PullRequest
from reviews.models import AgenticReview
from runs.models import TestRun
from tasks import runner as tasks
from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES
from tests.pulls_helpers import SWITCH, body

DEMO = SHIPPED_FIXTURES.with_name("github_demo.toml")


@pytest.fixture
def demo(local_mode, use_gateway, settings):
    from accounts.local_users import load_local_users
    from github.fixtures import Identity

    identities = {
        u.login: Identity(teams=set(u.teams), permissions=dict(u.permissions))
        for u in load_local_users()
    }
    settings.GITHUB_DEMO_FIXTURES_FILE = DEMO
    use_gateway(
        FixtureGateway.from_path(
            SHIPPED_FIXTURES, identities, pulls_path=SHIPPED_PULL_FIXTURES, demo_path=DEMO
        )
    )
    call_command("seed_demo")
    return local_mode


def _pull(number):
    return PullRequest.objects.get(number=number)


def _run(key):
    return TestRun.objects.get(driver_state__seeded=key)


def test_every_review_check_and_assignee_state_is_there(demo):
    assert {_pull(n).review_decision for n in (9101, 9102, 9106, 9108)} == {
        "review_required",
        "changes_requested",
        "approved",
        "",  # a draft nobody reviewed: "No review"
    }
    assert _pull(9107).review_decision == "review_required"  # its approval was dismissed
    assert _pull(9101).checks_state == _pull(9106).checks_state == "success"
    assert _pull(9102).checks_state == "failure"
    assert _pull(9103).checks_state == "pending" and _pull(9103).checks_passed
    assert _pull(9104).checks_state == "pending" and not _pull(9104).checks_passed
    assert _pull(9105).checks_state == ""
    assert _pull(9105).assignees == ["example-contributor-with-a-very-long-nam"]
    assert len(_pull(9103).assignees) > 5 and len(_pull(9103).people) > 5
    assert (_pull(9108).additions, _pull(9108).deletions, _pull(9108).draft) == (48213, 12907, True)
    assert _pull(9120).merged and _pull(9121).state == "closed" and not _pull(9121).merged


def test_every_run_review_and_autofill_state_is_there(demo):
    assert _run("waited-then-started").state == "in_progress"
    assert _run("queued-for-hours").state == "queued"
    assert _run("overdue").match_overdue
    assert _run("could-not-check").state == "in_progress"
    assert _run("timed-out").conclusion == "timed_out"
    assert _run("start-unfinished").state == "start_failed"
    assert _run("loop-works-commented").safe_comment_url
    statuses = {r.status for r in AgenticReview.objects.all()}
    assert statuses == {"queued", "running", "succeeded", "failed", "skipped"}
    autofills = {a.status for a in Autofill.objects.all()}
    assert autofills == {"queued", "running", "succeeded", "failed"}


def test_the_pages_open_and_held_tasks_stay_held(demo, local_client):
    tasks.settle_all()
    assert not tasks.any_waiting()
    assert AgenticReview.objects.filter(status__in=("queued", "running")).count() == 2
    assert Autofill.objects.filter(status__in=("queued", "running")).count() == 2
    for run in TestRun.objects.all():
        assert local_client.get(run.path).status_code == 200
    assert "Could not check just now" in body(local_client.get(_run("could-not-check").path))
    for autofill in Autofill.objects.all():
        assert local_client.get(autofill.path).status_code == 200
    for review in AgenticReview.objects.select_related("pull__repository"):
        assert local_client.get(review.path).status_code == 200
        if review.record:
            assert local_client.get(review.public_path).status_code == 200
    html = body(local_client.get("/all/"))
    assert "Assignees:</span>" in html and "No assignee" in html
    assert re.search(r'<li class="prrow-assignees-more" title="[^"]+">\+4 more</li>', html)
    assert re.search(r'<li class="who-more" title="[^"]+">\+4 more</li>', html)  # commenters
    assert re.search(r'<li class="who-more" title="example-maintainer-three">\+1 more</li>', html)


def test_one_person_is_arranged_once_and_the_others_are_left_alone(demo):
    arranged = get_user_model().objects.get(username="sample-contributor")
    assert TabSettings.objects.get().user == arranged
    assert {r.user for r in TabRepos.objects.all()} == {arranged}
    assert {c.user for c in ProjectChoiceForYours.objects.all()} == {arranged}
    counts = (TestRun.objects.count(), AgenticReview.objects.count(), Autofill.objects.count())
    # their own change, or a reset, stays
    TabSettings.objects.all().delete()
    TabRepos.objects.all().delete()
    ProjectChoiceForYours.objects.all().delete()
    call_command("seed_demo")
    assert not TabSettings.objects.exists() and not TabRepos.objects.exists()
    assert counts == (
        TestRun.objects.count(),
        AgenticReview.objects.count(),
        Autofill.objects.count(),
    )


def test_the_arranged_tabs_show(demo, local_client):
    local_client.get("/all/")
    token = local_client.cookies["csrftoken"].value
    local_client.post(SWITCH, {"login": "sample-contributor", "csrfmiddlewaretoken": token})
    html = body(local_client.get("/g/1/"))
    assert "Pump drivers" in html and "Test gear" in html


def test_nothing_more_is_seeded_where_the_github_data_is_real(local_mode, use_gateway, settings):
    from tests.pulls_helpers import shipped_gateway

    settings.GITHUB_DEMO_FIXTURES_FILE = DEMO
    use_gateway(shipped_gateway())
    local_mode(LIVE_READ)
    call_command("seed_demo")
    for model in (TestRun, AgenticReview, Autofill, TabSettings, TabRepos, ProjectChoiceForYours):
        assert not model.objects.exists()


def test_the_demo_configuration_seeds_what_it_has_strategies_for(
    local_mode, use_gateway, settings, use_registry
):
    """PROJECTS_CONFIG=webapp/fixtures/projects.demo.toml lacks some strategies."""
    use_registry(SHIPPED_FIXTURES.with_name("projects.demo.toml"))
    settings.GITHUB_DEMO_FIXTURES_FILE = DEMO
    use_gateway(
        FixtureGateway.from_path(
            SHIPPED_FIXTURES, {}, pulls_path=SHIPPED_PULL_FIXTURES, demo_path=DEMO
        )
    )
    call_command("seed_demo")
    assert TestRun.objects.filter(driver_state__seeded="timed-out").exists()
