"""manage.py housekeeping: each step saves what GitHub said; a step GitHub fails keeps what was
saved and does not stop the others; a run fails only for a bug. Canned HTTP and the invented
fixtures only."""

import pytest
import responses
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.utils import timezone

from github import apps
from housekeeping import run as housekeeping
from housekeeping import state
from housekeeping.models import Fact, Installation, Run
from pulls import discovery
from pulls.models import ProjectRepo
from registry import get_registry
from tests.apps_helpers import API, START, Clock, configure, token_body

pytestmark = pytest.mark.django_db

HOME_TOKENS = f"{API}/app/installations/99/access_tokens"


def installation(installation_id, login, selection="all"):
    return {
        "id": installation_id,
        "account": {"login": login, "type": "Organization"},
        "repository_selection": selection,
    }


@pytest.fixture
def app_mode(monkeypatch, settings):
    """Reads through the Apps: App A ("nightscout", home installation 99) and App B."""
    settings.LOCAL_MODE = None
    monkeypatch.setattr(apps, "now", Clock())
    configure(monkeypatch, "nightscout", app_id="1001", installation="99")
    configure(monkeypatch, "trio-harness", app_id="2002", installation="55")


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def listing(mocked, items):
    mocked.get(f"{API}/app/installations?per_page=100&page=1", json=items)


# ---------------------------------------------------------------- offline, as the local scripts


def test_offline_it_discovers_from_the_fixtures_and_asks_no_app(local_mode):
    ProjectRepo.objects.all().delete()  # (local_mode ran discovery already, as seed_demo does)
    record, succeeded = housekeeping.run()
    assert succeeded and record.ok
    steps = {s["step"]: s for s in record.steps}
    assert list(steps) == [
        "installations",
        "repo_privacy",
        "discovery",
        "repo_readers",
        "access_decisions",
        "home_reads_public",
        "closed_pulls",
        "sessions",
        "page_reads",
        "github_events",
    ]
    assert steps["installations"]["detail"].startswith("skipped")
    assert steps["repo_privacy"]["detail"].startswith("skipped")
    assert steps["discovery"]["detail"] == "trio: 16; loop: 12; rockit: 1; unifiedaid: 1"
    assert ProjectRepo.objects.filter(source="gitmodules").count() == 16 + 12
    # Rockit's organisation, less its root and an archived repository; UnifiedAID's, less its root
    # and a private repository in an organisation the app is not installed in
    found = ProjectRepo.objects.filter(source="org").values_list("repository__full_name")
    assert sorted(name for (name,) in found) == [
        "Nascence-Biomed/rockit-interfaces",
        "open-source-aid/adapter-trio",
    ]
    assert Run.objects.get() == record and record.finished_at is not None


def test_without_the_apps_credentials_each_connection_says_so(gateway):
    record, succeeded = housekeeping.run(["installations"])
    assert succeeded and record.ok
    assert record.steps[0]["detail"] == (
        "nightscout: not configured; trio-harness: not configured; "
        "nocturne-harness: not configured; osaid-review-bot: not configured"
    )


def test_expired_sessions_are_deleted_and_the_others_kept(gateway):
    now = timezone.now()
    Session.objects.create(session_key="old", session_data="x", expire_date=now.replace(year=2000))
    Session.objects.create(session_key="new", session_data="x", expire_date=now.replace(year=2999))
    housekeeping.run(["sessions"])
    assert list(Session.objects.values_list("session_key", flat=True)) == ["new"]


# ---------------------------------------------------------------- through the Apps


def test_it_saves_every_installation_and_whether_home_reads_public_ones(app_mode, mocked):
    listing(mocked, [installation(99, "nightscout"), installation(12, "LoopKit")])
    mocked.post(HOME_TOKENS, json=token_body("ghs_home", START + 3600), status=201)
    # App B: listed with its own JWT, installed on the harness's owner only
    mocked.get(
        f"{API}/app/installations?per_page=100&page=1",
        json=[installation(55, "jwoglom", "all")],
    )
    mocked.get(f"{API}/repos/jwoglom/TandemKit", json={"private": False})
    record, succeeded = housekeeping.run(["installations", "home_reads_public"])
    assert succeeded and record.ok, record.steps
    assert state.installation_for_repo("nightscout", "nightscout/Trio") == 99
    assert state.installation_for_repo("nightscout", "LoopKit/LoopWorkspace") == 12
    assert state.installation_for_repo("trio-harness", "jwoglom/trio-test-harness") == 55
    assert state.home_reads_public("nightscout") is True
    # the probe went to a repository a project lists that App A is not installed on
    [probe] = [c for c in mocked.calls if c.request.url.endswith("/repos/jwoglom/TandemKit")]
    assert probe.request.headers["Authorization"] == "Bearer ghs_home"


def test_home_does_not_read_public_ones_when_every_probe_is_refused(app_mode, mocked):
    state.save_installations(
        "nightscout", [{"id": 99, "account": "nightscout", "selection": "all"}]
    )
    mocked.post(HOME_TOKENS, json=token_body("ghs_home", START + 3600), status=201)
    for repo in ("jwoglom/TandemKit", "LoopKit/LoopWorkspace"):
        mocked.get(f"{API}/repos/{repo}", status=403, json={"message": "no"})
    # Rockit's root is private, and App A is not installed in its organisation: GitHub says 404
    mocked.get(f"{API}/repos/Nascence-Biomed/rockit", status=404, json={"message": "Not Found"})
    record, _ = housekeeping.run(["home_reads_public"])
    assert state.home_reads_public("nightscout") is False
    assert "does not read public repositories" in record.steps[0]["detail"]


def test_github_failing_a_step_keeps_what_was_saved_and_the_run_still_succeeds(app_mode, mocked):
    state.save_installations(
        "nightscout", [{"id": 99, "account": "nightscout", "selection": "all"}]
    )
    state.save_home_reads_public("nightscout", True)
    mocked.get(f"{API}/app/installations?per_page=100&page=1", status=502, json={})
    record, succeeded = housekeeping.run(["installations", "sessions"])
    assert succeeded  # an outage never blocks a deploy
    assert record.ok is False
    steps = {s["step"]: s for s in record.steps}
    assert steps["installations"]["ok"] is False and "GitHub" in steps["installations"]["detail"]
    assert steps["sessions"]["ok"] is True  # the other steps still ran
    assert state.installation_for_repo("nightscout", "nightscout/Trio") == 99  # kept
    assert Fact.objects.get().value is True


def test_a_bug_in_a_step_fails_the_run_after_the_others(gateway, monkeypatch):
    def broken():
        raise KeyError("a bug")

    monkeypatch.setattr(
        housekeeping, "STEPS", (("broken", broken), ("sessions", housekeeping.sessions))
    )
    record, succeeded = housekeeping.run()
    assert succeeded is False
    assert [s["ok"] for s in record.steps] == [False, True]
    with pytest.raises(CommandError):
        call_command("housekeeping")


def test_the_command_prints_each_step(gateway, capsys):
    call_command("housekeeping", "discovery")
    out = capsys.readouterr().out
    assert out.startswith("discovery: ok in ")
    assert "trio: 16" in out
    assert Installation.objects.count() == 0


def test_a_page_reads_what_the_run_saved(gateway):
    trio = get_registry().project("trio")
    assert discovery.discovered_repos(trio) == ()
    call_command("housekeeping", "discovery")
    assert len(discovery.discovered_repos(trio)) == 16


# ---------------------------------------------------------------- an organisation's repositories


def org_row(name, **extra):
    return {
        "full_name": f"Nascence-Biomed/{name}",
        "private": True,
        "fork": False,
        "default_branch": "main",
        "html_url": f"https://github.com/Nascence-Biomed/{name}",
        "owner": {"login": "Nascence-Biomed"},
        **extra,
    }


def test_rockit_is_listed_with_app_as_installation_in_its_organisation(app_mode, mocked):
    state.save_installations(
        "nightscout", [{"id": 77, "account": "Nascence-Biomed", "selection": "all"}]
    )
    mocked.post(
        f"{API}/app/installations/77/access_tokens",
        json=token_body("ghs_rockit", START + 3600),
        status=201,
    )
    mocked.get(
        f"{API}/orgs/Nascence-Biomed/repos",
        json=[org_row("rockit"), org_row("example-driver"), org_row("example-old", archived=True)],
    )
    rockit = get_registry().project("rockit")
    assert discovery.refresh(rockit) == ("Nascence-Biomed/example-driver",)
    [listing_call] = [c for c in mocked.calls if "/orgs/Nascence-Biomed/repos" in c.request.url]
    assert listing_call.request.headers["Authorization"] == "Bearer ghs_rockit"


def test_without_an_installation_only_its_public_repositories_are_listed(app_mode, mocked):
    state.save_installations(
        "nightscout", [{"id": 99, "account": "nightscout", "selection": "all"}]
    )
    state.save_home_reads_public("nightscout", True)
    mocked.post(HOME_TOKENS, json=token_body("ghs_home", START + 3600), status=201)
    # what GitHub gives a token that reads only public repositories
    mocked.get(f"{API}/orgs/Nascence-Biomed/repos", json=[org_row("example-site", private=False)])
    rockit = get_registry().project("rockit")
    assert discovery.refresh(rockit) == ("Nascence-Biomed/example-site",)
    [listing_call] = [c for c in mocked.calls if "/orgs/Nascence-Biomed/repos" in c.request.url]
    assert listing_call.request.headers["Authorization"] == "Bearer ghs_home"


def test_with_nothing_that_reads_it_the_organisation_lists_nothing_and_asks_nothing(
    app_mode, mocked
):
    state.save_home_reads_public("nightscout", False)
    rockit = get_registry().project("rockit")
    assert discovery.refresh(rockit) == ()
    assert not [c for c in mocked.calls if "/orgs/Nascence-Biomed/repos" in c.request.url]


# ---------------------------------------------------------------- a snapshot


def test_inside_a_snapshot_the_questions_are_answered_without_the_database(
    db, django_assert_num_queries
):
    state.save_installations(
        "nightscout",
        [
            {"id": 7, "account": "Nightscout", "selection": "all"},
            {
                "id": 8,
                "account": "someone",
                "selection": "selected",
                "repositories": ["someone/trio"],
            },
        ],
    )
    state.save_home_reads_public("nightscout", True)
    with django_assert_num_queries(2):
        held = state.snapshot()
    with django_assert_num_queries(0), state.using(held):
        assert state.installation_for_repo("nightscout", "nightscout/Trio") == 7
        assert state.installation_for_repo("nightscout", "Someone/Trio") == 8
        assert state.installation_for_repo("nightscout", "someone/other") is None
        assert state.installation_for_repo("another", "nightscout/Trio") is None
        assert state.installation_for_account("nightscout", "NIGHTSCOUT") == 7
        assert state.installation_for_account("nightscout", "nobody") is None
        assert state.home_reads_public("nightscout") is True
        assert state.home_reads_public("another") is False
    # the same answers as the database gives
    assert state.installation_for_repo("nightscout", "Someone/Trio") == 8
    assert state.installation_for_account("nightscout", "NIGHTSCOUT") == 7


def test_a_snapshot_is_what_was_saved_when_it_was_taken(db):
    held = state.snapshot()
    state.save_installations("nightscout", [{"id": 7, "account": "nightscout", "selection": "all"}])
    with state.using(held):
        assert state.installation_for_account("nightscout", "nightscout") is None
    assert state.installation_for_account("nightscout", "nightscout") == 7
