"""The API's writes: the pages' buttons, through the pages' own code. Each is checked for what it
does and for every refusal its page has, with the same sentence and status. The invented GitHub
and the stand-in drivers only: the driver's start and the autofill process are recorded, never
run for real."""

import pytest
from django.contrib.auth.models import User

from autofill import backends, runner
from autofill.models import FAILED, QUEUED, SUCCEEDED, Autofill
from drivers import get_driver
from github import GitHubUnavailable
from github.fixtures import simulate_outage
from hometabs.layout import RepoRule
from hometabs.store import save_repo_rule, save_yours_choices
from runs.flow import (
    CANCEL_CANNOT,
    CANCEL_NO_ACCESS,
    CANCEL_NOT_SENT,
    CANCEL_NOT_YOURS,
    CANCEL_UNCONFIRMED,
    UNCONFIRMED,
)
from runs.models import AuditEvent, TestRun
from tests.autofill_helpers import TANDEM_HEAD, person
from tests.follow_helpers import make_run, scripted
from tests.pulls_helpers import switch
from tests.runs_helpers import DEPLOYED
from tests.test_runs_live_checks import NOT_IN_TEAM, Changing, kept
from tests.test_runs_live_checks import UNCONFIRMED as ACCESS_UNCONFIRMED

API = "/api/v1/"
TANDEM = {"repo": "jwoglom/TandemKit", "number": 9004}
TRIO = {**TANDEM, "project": "trio", "strategy": "simulator"}


# ---------------------------------------------------------------- the client


class Api:
    """A browser's session, sending JSON with the CSRF token as a script would (X-CSRFToken,
    from the csrftoken cookie)."""

    def __init__(self, client):
        self.client = client

    def token(self) -> str:
        if "csrftoken" not in self.client.cookies:
            self.client.get(API + "me/")  # sets it, as any page does
        return self.client.cookies["csrftoken"].value

    def post(self, path, data=None, *, csrf=True):
        headers = {"HTTP_X_CSRFTOKEN": self.token()} if csrf else {}
        return self.client.post(API + path, data or {}, content_type="application/json", **headers)

    def get(self, path):
        return self.client.get(API + path)


def ok(response, status=200) -> dict:
    assert response.status_code == status, response.content
    return response.json()


def refused(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.content
    data = response.json()
    assert data["code"] == code, data
    return data


@pytest.fixture
def api(local_client):
    """Offline local mode, signed in as example-dev (may start Trio tests, not Loop's)."""
    return Api(local_client)


@pytest.fixture
def dispatched(monkeypatch):
    """Every start a driver is handed: (driver, run id, inputs). The stand-in still plays it, as
    on the pages; nothing leaves the process."""
    calls = []
    for key in ("fake",):
        driver = get_driver(key)
        real = driver.start

        def recorded(run, inputs, real=real, key=key):
            calls.append((key, run.pk, dict(inputs)))
            return real(run, inputs)

        monkeypatch.setattr(driver, "start", recorded)
    return calls


def only_run() -> TestRun:
    return TestRun.objects.get()


# ---------------------------------------------------------------- the gate in front of writes


def test_a_write_with_nobody_signed_in_is_refused_in_json(client):
    response = client.post(API + "runs/", {}, content_type="application/json")
    assert response.status_code == 401 and response.json()["code"] == "not_authenticated"


def test_a_session_write_needs_the_csrf_token(api, dispatched):
    for path, body in (
        ("runs/", {**TRIO, "confirm": True}),
        ("runs/preview/", TRIO),
        ("autofills/", TRIO),
        ("pulls/refresh/", {}),
    ):
        response = api.post(path, body, csrf=False)
        assert response.status_code == 403, path
        assert "CSRF" in response.json()["detail"]
    assert not TestRun.objects.exists() and not Autofill.objects.exists() and dispatched == []


def test_a_body_that_is_not_what_the_endpoint_takes_is_a_400(api):
    data = refused(api.post("runs/preview/", {"repo": "not a repo", "number": 0}), 400, "invalid")
    assert {"repo", "number", "project", "strategy"} <= set(data["errors"])


# ---------------------------------------------------------------- the confirm step


def test_preview_says_what_would_run_and_starts_nothing(api, dispatched):
    data = ok(api.post("runs/preview/", {**TRIO, "values": {"agent_instructions": "look"}}))
    assert data["starts"] is True
    assert data["pull"]["repo"] == "jwoglom/TandemKit" and data["pull"]["head_sha"] == TANDEM_HEAD
    assert data["project"] == {"key": "trio", "name": "Trio"}
    assert data["strategy"]["label"] == "Simulator test"
    assert data["runner"]["key"] == "actions" and data["runner"]["starts_a_run"] is True
    assert data["instructions"] == "look" and data["values"]["pump"] == "faketandem"
    assert [o["label"] for o in data["options"]][:2] == ["Pump", "Pump setup"]
    # the stand-in's
    assert data["outcome_choices"][:4] == ["works", "partial", "broken", "inconclusive"]
    assert "warning" in data and "command" not in data
    assert not TestRun.objects.exists() and dispatched == []


def test_preview_of_the_runner_that_gives_a_command_gives_it(api):
    data = ok(api.post("runs/preview/", {**TRIO, "runner": "command"}))
    assert data["starts"] is False and data["command"]
    assert not TestRun.objects.exists()


def test_a_model_alias_from_before_full_ids_is_still_taken(api):
    values = {"claude_model": "opus", "claude_effort": "high"}
    data = ok(api.post("runs/preview/", {**TRIO, "runner": "command", "values": values}))
    assert "-f claude_model=claude-opus-5-6 -f claude_effort=high" in data["command"]
    assert data["values"]["claude_model"] == "claude-opus-5-6"


def test_preview_values_that_do_not_fit_say_which(api):
    # TandemKit is tested on the emulated Tandem pump only, as its form says
    data = refused(
        api.post("runs/preview/", {**TRIO, "values": {"pump": "simulator"}}), 400, "invalid_values"
    )
    assert "pump" in data["errors"] and "Select a valid choice" in " ".join(data["errors"]["pump"])


def test_preview_refuses_what_the_confirm_page_refuses(api):
    data = refused(api.post("runs/preview/", {**TRIO, "strategy": "nope"}), 400, "refused")
    assert data["detail"] == "That test strategy does not exist."
    switch(api.client, "another-example")  # may start Loop tests, not Trio's
    data = refused(api.post("runs/preview/", TRIO), 403, "forbidden")
    assert data["detail"].startswith("You cannot start Trio tests.")
    # on record, as the confirm page's refusals are
    assert AuditEvent.objects.filter(action="start_refused").count() == 2


def test_a_pull_request_no_project_lists_is_a_404(api):
    response = api.post("runs/preview/", {**TRIO, "repo": "someone-else/elsewhere"})
    assert response.status_code == 404


# ---------------------------------------------------------------- the start


def test_a_start_needs_confirm_as_the_confirm_page_needs_its_button(api, dispatched):
    data = refused(api.post("runs/", TRIO), 400, "confirm_required")
    assert "/api/v1/runs/preview/" in data["detail"]
    assert not TestRun.objects.exists() and dispatched == []


def test_a_start_starts_the_run_as_the_page_does(api, dispatched):
    data = ok(
        api.post(
            "runs/",
            {
                **TRIO,
                "confirm": True,
                "values": {"agent_instructions": "look"},
                "outcome": "broken",
            },
        ),
        201,
    )
    run = only_run()
    assert data["id"] == run.pk and data["url"] == f"/runs/{run.pk}/"
    assert data["state"] == "queued" and data["instructions"] == "look"
    assert (run.project_key, run.strategy_key, run.runner_key) == ("trio", "simulator", "actions")
    assert run.requested_login == "example-dev"
    assert run.inputs == {
        "submodules": "jwoglom/TandemKit#9004",
        "app": "trio",
        "agent_instructions": "look",
        "pump": "faketandem",
    }
    assert run.driver_state["outcome"] == "broken"  # offline only, as on the confirm page
    assert dispatched == [("fake", run.pk, run.inputs)]
    [event] = AuditEvent.objects.filter(action="start")
    assert (event.login, event.run_id) == ("example-dev", run.pk)


def test_json_values_reach_the_form_as_its_page_sends_them():
    from api.writes import _post

    post = _post(
        {
            "project": "demo",
            "strategy": "s",
            "runner": "",
            "values": {"verbose": True, "loud": False, "count": 3, "notes": "hi"},
        }
    )
    # a ticked box sends "true", an unticked one nothing, the rest as text; no empty runner
    assert post.dict() == {
        "project": "demo",
        "strategy": "s",
        "f_verbose": "true",
        "f_count": "3",
        "f_notes": "hi",
    }


def test_the_same_test_with_the_same_options_twice_is_a_409_naming_the_run(api, dispatched):
    body = {**TRIO, "confirm": True, "values": {"agent_instructions": "look"}}
    run_id = ok(api.post("runs/", body), 201)["id"]
    data = refused(api.post("runs/", body), 409, "duplicate")
    assert (
        data["detail"] == "This pull request is already being tested this way, with these options."
    )
    assert data["duplicate"] == {"id": run_id, "url": f"/runs/{run_id}/"}
    # the confirm step says so too
    assert refused(api.post("runs/preview/", body), 409, "duplicate")["duplicate"]["id"] == run_id
    assert TestRun.objects.count() == 1 and len(dispatched) == 1


def test_the_personal_limit_is_a_429_with_the_pages_sentence(api, dispatched):
    for n in range(6):  # 6 Simulator tests every 6 hours
        body = {**TRIO, "confirm": True, "values": {"agent_instructions": f"look {n}"}}
        ok(api.post("runs/", body), 201)
    data = refused(
        api.post("runs/", {**TRIO, "confirm": True, "values": {"agent_instructions": "again"}}),
        429,
        "limit",
    )
    assert "Simulator test" in data["detail"]
    assert TestRun.objects.count() == 6 and len(dispatched) == 6


def test_someone_who_may_not_start_the_projects_tests_is_refused(api, dispatched):
    switch(api.client, "another-example")
    data = refused(api.post("runs/", {**TRIO, "confirm": True}), 403, "forbidden")
    assert data["detail"].startswith("You cannot start Trio tests.")
    assert not TestRun.objects.exists() and dispatched == []
    [event] = AuditEvent.objects.filter(action="start_refused")
    assert event.login == "another-example"


def test_the_runner_that_gives_a_command_starts_nothing(api, dispatched):
    data = refused(
        api.post("runs/", {**TRIO, "confirm": True, "runner": "command"}), 400, "refused"
    )
    assert data["detail"].endswith("starts nothing here: it gives a command.")
    assert not TestRun.objects.exists() and dispatched == []


def test_values_that_do_not_fit_start_nothing_and_are_on_record(api, dispatched):
    body = {**TRIO, "confirm": True, "values": {"pump": "simulator"}}
    assert "pump" in refused(api.post("runs/", body), 400, "invalid_values")["errors"]
    assert not TestRun.objects.exists() and dispatched == []
    [event] = AuditEvent.objects.filter(action="start_refused")
    assert event.detail.startswith("The values do not fit the form.")


def test_github_unreachable_at_the_start_is_a_503_and_starts_nothing(api, dispatched):
    api.post("runs/preview/", TRIO)  # the pull request saved
    simulate_outage(True)
    try:
        data = refused(api.post("runs/", {**TRIO, "confirm": True}), 503, "github_unavailable")
    finally:
        simulate_outage(False)
    assert data["detail"] == UNCONFIRMED
    assert not TestRun.objects.exists() and dispatched == []


# ---------------------------------------------------------------- the start, deployed


@pytest.fixture
def gw(use_gateway):
    from github.fixtures import Identity
    from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES

    return use_gateway(
        Changing.from_path(
            SHIPPED_FIXTURES,
            {"someone": Identity(teams={"nightscout/trio-codeowners"})},
            pulls_path=SHIPPED_PULL_FIXTURES,
        )
    )


@pytest.fixture
def deployed(client, gw, django_user_model, use_registry):
    """Signed in with GitHub as someone in the demo project's team, the pull request opened."""
    use_registry(DEPLOYED)
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    assert client.get("/pr/jwoglom/TandemKit/9004/testing/").status_code == 200
    gw.asked.clear()
    return Api(client)


DEMO = {**TANDEM, "project": "demo", "strategy": "s"}


def test_deployed_a_start_asks_github_about_the_person_now(deployed, gw, dispatched):
    ok(deployed.post("runs/", {**DEMO, "confirm": True}), 201)
    assert gw.asked == [("team", "nightscout/trio-codeowners", "someone")]
    assert len(dispatched) == 1


def test_deployed_someone_taken_out_of_the_team_since_is_refused_at_the_start(
    deployed, gw, dispatched
):
    gw.identities["someone"].teams.clear()
    # the confirm step goes by the session's copy, as the confirm page does
    assert ok(deployed.post("runs/preview/", DEMO))["starts"] is True
    data = refused(deployed.post("runs/", {**DEMO, "confirm": True}), 403, "forbidden")
    assert data["detail"].startswith(NOT_IN_TEAM)
    assert not TestRun.objects.exists() and dispatched == []
    assert kept(deployed.client, "demo") is False


def test_deployed_access_github_cannot_confirm_is_refused(deployed, gw, dispatched):
    gw.identity_down = True
    data = refused(deployed.post("runs/", {**DEMO, "confirm": True}), 403, "forbidden")
    assert data["detail"] == ACCESS_UNCONFIRMED
    assert not TestRun.objects.exists() and dispatched == []


def test_deployed_a_pull_request_github_cannot_read_at_the_start_is_a_503(deployed, gw, dispatched):
    gw.pull_error = GitHubUnavailable("down")
    data = refused(deployed.post("runs/", {**DEMO, "confirm": True}), 503, "github_unavailable")
    assert data["detail"] == UNCONFIRMED
    assert not TestRun.objects.exists() and dispatched == []
    [event] = AuditEvent.objects.filter(action="start_refused")
    assert event.detail == UNCONFIRMED


# ---------------------------------------------------------------- cancel


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


def test_cancel_stops_your_own_active_run(api, fake_pair):
    driver, _ = fake_pair
    run = make_run(person("example-dev"), state="in_progress")
    data = ok(api.post(f"runs/{run.pk}/cancel/"))
    assert data["id"] == run.pk and data["cancelled_by"] == "example-dev"
    assert driver.count("cancel") == 1
    assert AuditEvent.objects.filter(action="cancel", run=run).count() == 1


def test_cancel_of_someone_elses_run_is_refused(api, fake_pair):
    driver, _ = fake_pair
    run = make_run(person("another-example"), state="in_progress")
    data = refused(api.post(f"runs/{run.pk}/cancel/"), 403, "forbidden")
    assert data["detail"] == CANCEL_NOT_YOURS
    assert driver.count("cancel") == 0


def test_cancel_of_a_strategy_that_cannot_stop_is_a_409(api, fake_pair):
    from tests.follow_helpers import snapshot

    run = make_run(person("example-dev"), strategy_snapshot=snapshot(capabilities=["steps"]))
    assert refused(api.post(f"runs/{run.pk}/cancel/"), 409, "cannot_cancel")["detail"] == (
        CANCEL_CANNOT
    )


def test_cancel_of_a_run_that_has_ended_is_a_409(api, fake_pair):
    run = make_run(person("example-dev"), state="completed", conclusion="success")
    data = refused(api.post(f"runs/{run.pk}/cancel/"), 409, "ended")
    assert data["run"]["id"] == run.pk
    assert not AuditEvent.objects.filter(action="cancel").exists()


def test_cancel_the_backend_would_not_take_is_a_502(api, fake_pair, monkeypatch):
    driver, _ = fake_pair
    run = make_run(person("example-dev"), state="in_progress")

    def broken(run):
        raise RuntimeError("no")

    monkeypatch.setattr(driver, "cancel", broken)
    assert refused(api.post(f"runs/{run.pk}/cancel/"), 502, "not_sent")["detail"] == (
        CANCEL_NOT_SENT
    )


def test_cancel_of_a_run_that_does_not_exist_is_a_404(api):
    assert api.post("runs/999999/cancel/").status_code == 404


def test_deployed_cancel_by_someone_taken_out_of_the_team_since_is_refused(deployed, gw, fake_pair):
    driver, _ = fake_pair
    run = make_run(person("someone"), state="in_progress", project_key="demo", strategy_key="s")
    gw.identities["someone"].teams.clear()
    data = refused(deployed.post(f"runs/{run.pk}/cancel/"), 403, "forbidden")
    assert data["detail"] == CANCEL_NO_ACCESS and driver.count("cancel") == 0
    assert AuditEvent.objects.filter(action="cancel_refused").count() == 1
    # that was their one project: from now on the gate refuses them, as it does on the pages
    assert refused(deployed.get("me/"), 403, "access_denied")


def test_deployed_cancel_github_cannot_confirm_stops_nothing(deployed, gw, fake_pair):
    driver, _ = fake_pair
    run = make_run(person("someone"), state="in_progress", project_key="demo", strategy_key="s")
    gw.identity_down = True
    data = refused(deployed.post(f"runs/{run.pk}/cancel/"), 403, "forbidden")
    assert data["detail"] == CANCEL_UNCONFIRMED and driver.count("cancel") == 0
    assert AuditEvent.objects.filter(action="cancel_refused").count() == 1


# ---------------------------------------------------------------- autofill


@pytest.fixture
def spawned(settings, tmp_path, monkeypatch):
    """The autofill process, never started: the autofills it would have run."""
    settings.DATA_DIR = tmp_path
    settings.AUTOFILL_BACKEND = "auto"  # offline: the stand-in
    monkeypatch.setattr(backends, "_pause", lambda seconds: None)
    started: list[int] = []
    monkeypatch.setattr(runner, "spawn", lambda autofill: started.append(autofill.pk))
    return started


def test_autofill_asks_for_one_as_the_button_does(api, spawned):
    data = ok(api.post("autofills/", TRIO), 201)
    autofill = Autofill.objects.get()
    assert data["id"] == autofill.pk and data["url"] == autofill.path
    assert data["status"] == QUEUED and data["head_sha"] == TANDEM_HEAD
    assert spawned == [autofill.pk]
    assert (autofill.project_key, autofill.strategy_key, autofill.requested_login) == (
        "trio",
        "simulator",
        "example-dev",
    )
    assert not TestRun.objects.exists()


def test_autofill_gives_the_pending_one_rather_than_a_second(api, spawned):
    first = ok(api.post("autofills/", TRIO), 201)["id"]
    assert ok(api.post("autofills/", TRIO), 200)["id"] == first
    assert Autofill.objects.count() == 1 and spawned == [first]
    Autofill.objects.update(status=SUCCEEDED)
    assert ok(api.post("autofills/", TRIO), 201)["id"] != first


def test_autofill_for_someone_who_cannot_start_the_test_is_refused(api, spawned):
    switch(api.client, "another-example")
    data = refused(api.post("autofills/", TRIO), 403, "forbidden")
    assert data["detail"] == "Autofill is for people who can start this test."
    assert not Autofill.objects.exists() and spawned == []


def test_autofill_of_a_test_with_none_set_up_is_refused(api, spawned):
    data = refused(api.post("autofills/", {**TRIO, "strategy": "nope"}), 403, "forbidden")
    assert data["detail"] == "That test does not exist for this pull request."


def test_autofill_daily_limit_is_a_429(api, spawned):
    for _ in range(runner.DAILY_LIMIT):
        ok(api.post("autofills/", TRIO), 201)
        Autofill.objects.update(status=FAILED)
    data = refused(api.post("autofills/", TRIO), 429, "limit")
    assert data["detail"].startswith("You have used your 20 autofills for today.")
    assert Autofill.objects.count() == runner.DAILY_LIMIT


def test_autofill_with_github_down_is_a_503(api, spawned):
    api.post("runs/preview/", TRIO)  # the pull request saved
    simulate_outage(True)
    try:
        data = refused(api.post("autofills/", TRIO), 503, "github_unavailable")
    finally:
        simulate_outage(False)
    assert data["detail"].startswith("GitHub could not be reached just now")
    assert not Autofill.objects.exists() and spawned == []


def test_autofill_off_on_this_server_is_refused(api, spawned, settings):
    settings.AUTOFILL_BACKEND = "off"
    data = refused(api.post("autofills/", TRIO), 403, "forbidden")
    assert data["detail"] == "Autofill is not available on this server."


# ---------------------------------------------------------------- a list's Refresh


@pytest.fixture
def reads(api, use_gateway):
    from pulls import background
    from tests.pulls_helpers import Spy, discover, gateway_from, shipped_data

    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    background.run_once(force=True)
    spy.reset()
    return spy


def test_refresh_reads_the_lists_repositories_now_then_holds_back(api, reads):
    data = ok(api.post("pulls/refresh/", {"project": "trio"}))
    assert "nightscout/Trio" in data["repos"] and "nightscout/nocturne" not in data["repos"]
    assert data["held_back_since"] is None
    assert reads.count("list_open_pulls") == len(data["repos"])
    reads.reset()
    again = ok(api.post("pulls/refresh/", {"project": "trio"}))
    assert again["held_back_since"] is not None  # pressed a moment ago: not read again
    assert reads.count("list_open_pulls") == 0


def test_refresh_covers_what_your_tabs_list(api, reads):
    ok(api.get("me/"))
    user = User.objects.get(username="example-dev")
    save_repo_rule(user, "trio", RepoRule("only", ("LoopKit/Loop",)))
    for asked in ({"project": "trio"}, {"scope": "yours"}):
        assert ok(api.post("pulls/refresh/", asked))["repos"] == ["LoopKit/Loop"]


def test_refresh_of_your_projects_follows_their_own_choice(api, reads):
    ok(api.get("me/"))
    user = User.objects.get(username="example-dev")
    save_repo_rule(user, "yours:trio", RepoRule("only", ("LoopKit/Loop",)))
    assert ok(api.post("pulls/refresh/", {"scope": "yours"}))["repos"] == ["LoopKit/Loop"]
    assert "nightscout/Trio" in ok(api.post("pulls/refresh/", {"project": "trio"}))["repos"]


def test_refresh_of_your_projects_or_one_repository(api, reads):
    yours = ok(api.post("pulls/refresh/", {"scope": "yours"}))["repos"]
    assert "nightscout/Trio" in yours and "LoopKit/LoopWorkspace" not in yours
    save_yours_choices(User.objects.get(username="example-dev"), {"loop": True, "trio": False})
    chosen = ok(api.post("pulls/refresh/", {"scope": "yours"}))["repos"]
    assert "LoopKit/Loop" in chosen and "nightscout/Trio" not in chosen
    one = ok(api.post("pulls/refresh/", {"repo": "nightscout/nocturne"}))["repos"]
    assert one == ["nightscout/nocturne"]
    assert refused(api.post("pulls/refresh/", {"project": "nope"}), 400, "invalid")
