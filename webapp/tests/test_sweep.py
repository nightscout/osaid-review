"""The phase 1 sweep: the demo configuration and the demo_limits command (so every state of the
interface design can be reached from the seeded data), and a few small fixes found on the way."""

from dataclasses import replace
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from osaid_review.localmode import LIVE_READ
from registry import describe
from registry.loader import load_path
from runs import limits
from runs.models import TestRun
from tests.pulls_helpers import SWITCH, body, shipped_gateway

ROOT = Path(__file__).resolve().parent.parent
DEMO_CONFIG = ROOT / "fixtures" / "projects.demo.toml"


@pytest.fixture
def seeded(local_mode, use_gateway):
    use_gateway(shipped_gateway())
    call_command("seed_demo")


def user(login: str):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(username=login)


def strategy():
    from registry import get_registry

    return get_registry().project("trio").strategy("simulator")


def runner():
    """The runner the pressure runs are counted against: Actions, the strategy's first."""
    return strategy().runner("actions")


def here():
    """The runner on this computer, which `demo_limits busy` keeps busy."""
    return strategy().runner("local")


# ---------------------------------------------------------------- the demo configuration


def test_the_demo_configuration_is_valid_and_adds_what_the_shipped_one_lacks():
    demo = load_path(DEMO_CONFIG)
    shipped = load_path(ROOT / "config" / "projects.toml")
    assert [p.key for p in demo.projects] == [p.key for p in shipped.projects]
    assert demo.project("trio").forks and not shipped.project("trio").forks
    assert [s.key for s in demo.project("nocturne").strategies] == ["walkthrough", "compare"]
    assert [s.key for s in demo.project("loop").strategies] == ["build"]
    assert not demo.project("loop").strategy("build").runners[0].can_read_private
    # Trio's strategy is the shipped one, word for word, but that its machines can read the
    # invented private repository (the one place the demo has one)
    kit = "example-org/private-kit"
    assert demo.project("trio").extra_repos == (*shipped.project("trio").extra_repos, kit)
    demo_runners = [r for s in demo.project("trio").strategies for r in s.runners]
    assert [r.can_read_private for r in demo_runners if r.can_read_private] == [(kit,), (kit,)]
    assert [
        replace(s, runners=tuple(replace(r, can_read_private=()) for r in s.runners))
        for s in demo.project("trio").strategies
    ] == list(shipped.project("trio").strategies)
    # Of the shipped runners, only Rockit's and UnifiedAID's read private repositories, each its
    # own organisation's
    assert not any(
        r.can_read_private
        for s in shipped.projects
        if s.key not in ("rockit", "unifiedaid")
        for st in s.strategies
        for r in st.runners
    )
    for key, owner in (("rockit", "Nascence-Biomed/"), ("unifiedaid", "open-source-aid/")):
        private = {
            repo
            for st in shipped.project(key).strategies
            for r in st.runners
            for repo in r.can_read_private
        }
        assert private and all(repo.startswith(owner) for repo in private)


def test_with_the_demo_configuration_every_state_of_the_picker_can_be_reached(
    local_client, use_gateway, use_registry
):
    use_gateway(shipped_gateway())
    use_registry(DEMO_CONFIG)
    call_command("sync_prs")
    # an own fork of Trio can be tested; an own fork of Nocturne is view only, and says why
    html = body(local_client.get("/pr/example-dev/Trio/12/testing/?project=trio"))
    assert "Try a compact layout for the bolus sheet" in html
    page = body(local_client.get("/pr/example-dev/nocturne/3/testing/?project=nocturne"))
    assert "Owning this fork does not count." in page
    assert "Nocturne · Browser walkthrough" in page and "Nocturne · API comparison" in page
    # a private repository the strategy's machines cannot read
    local_client.post(SWITCH, {"login": "another-example", "next": "/"})
    page = body(local_client.get("/pr/example-org/private-kit/3/testing/?project=loop"))
    assert "The Build check cannot read this private repository" in page
    # and one Trio's can
    page = body(local_client.get("/pr/example-org/private-kit/3/testing/?project=trio"))
    assert "The Simulator test cannot read" not in page and "GitHub Actions cannot read" not in page


# ---------------------------------------------------------------- demo_limits


def test_busy_keeps_this_computer_busy_for_every_project_and_clear_frees_it(seeded):
    from registry import get_registry

    loop = get_registry().project("loop").strategy("simulator")
    assert not limits.status(user("example-dev"), strategy(), here()).busy
    call_command("demo_limits", "busy")
    call_command("demo_limits", "busy")  # idempotent
    status = limits.status(user("example-dev"), strategy(), here())
    assert status.busy and len(status.active) == 1
    assert status.blocked == "Busy: a test is already running on this computer."
    assert limits.status(user("example-dev"), loop, loop.runner("local")).busy  # the same Mac
    assert not limits.status(user("example-dev"), strategy(), runner()).busy  # GitHub queues
    call_command("demo_limits", "clear")
    assert not limits.status(user("example-dev"), strategy(), here()).busy


def test_used_up_uses_up_example_devs_six_hours_and_only_theirs(seeded):
    call_command("demo_limits", "used-up")
    status = limits.status(user("example-dev"), strategy(), runner())
    assert status.used_up and not status.busy
    assert status.used_up_message.startswith(
        "You have started 6 Simulator tests in the last 6 hours."
    )
    assert "Your next one is available at" in status.used_up_message
    assert not limits.status(user("sample-contributor"), strategy(), runner()).used_up
    call_command("demo_limits", "clear")
    assert not limits.status(user("example-dev"), strategy(), runner()).used_up


def test_clear_leaves_the_seeded_demo_alone(seeded):
    before = TestRun.objects.count()
    call_command("demo_limits", "busy")
    call_command("demo_limits", "used-up")
    call_command("demo_limits", "clear")
    assert TestRun.objects.count() == before


def test_the_pages_say_it_and_the_button_is_off(seeded, local_client, settings):
    settings.LOCAL_RUNS = True
    call_command("demo_limits", "used-up")
    form = "/pr/nightscout/Trio/9001/testing/new/?project=trio&strategy=simulator"
    html = body(local_client.get(form))
    assert "You have started 6 Simulator tests in the last 6 hours." in html
    # GitHub Actions, the selected runner, is used up: its button is off, and stays off for it
    assert 'data-blocked="actions" disabled>Review and start</button>' in html
    call_command("demo_limits", "clear")
    call_command("demo_limits", "busy")
    busy = TestRun.objects.get(driver_state__seeded="pressure-busy")
    html = body(local_client.get(form + "&runner=local"))
    assert "Busy: a test is already running on this computer." in html
    assert f'href="{busy.path}"' in html
    assert 'data-blocked="local" disabled>Review and start</button>' in html


def test_it_works_in_local_mode_only(db):
    with pytest.raises(CommandError, match="local mode only"):
        call_command("demo_limits", "busy")


def test_it_adds_no_invented_runs_where_the_github_data_is_real(local_mode):
    local_mode(LIVE_READ)
    with pytest.raises(CommandError, match="offline local mode only"):
        call_command("demo_limits", "busy")
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- small fixes


def test_a_comment_for_a_verdict_that_could_not_be_read_is_not_offered(seeded, local_client):
    too_large = TestRun.objects.get(driver_state__seeded="report-too-large")
    assert too_large.comment and not too_large.verdict
    html = body(local_client.get(too_large.path))
    assert "The report was too large to copy here." in html
    assert "Comment for the pull request" not in html
    works = TestRun.objects.get(driver_state__seeded="works")
    assert "Comment for the pull request" in body(local_client.get(works.path))


def test_a_strategy_that_always_takes_the_same_time_says_so_once():
    assert describe.minutes_words(30, 90) == "30 to 90 minutes"
    assert describe.minutes_words(5, 5) == "5 minutes"
    assert describe.minutes_words(1, 1) == "1 minute"


def test_the_run_page_counts_the_seconds_since_the_last_check_by_itself(seeded, local_client):
    running = TestRun.objects.get(driver_state__seeded="running")
    html = body(local_client.get(running.path))
    assert 'data-checked data-seconds="' in html
