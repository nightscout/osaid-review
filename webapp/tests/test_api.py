"""The JSON API (/api/v1/): the gate in front of it, each endpoint, its filters and pages, and that
it neither writes nor asks GitHub about pull requests. The invented fixtures only."""

import pytest
from django.contrib.auth.models import User

from accounts import middleware
from drivers.base import Status
from github import GitHubUnavailable
from hometabs.layout import RepoRule
from hometabs.store import save_repo_rule, save_yours_choices
from pulls import background
from pulls.models import PullRequest
from runs.models import COMPLETED, QUEUED
from tests.autofill_helpers import make_autofill, person
from tests.follow_helpers import make_pull, make_run, scripted, synced
from tests.pulls_helpers import Spy, discover, gateway_from, shipped_data, switch

API = "/api/v1/"
PULL_READS = ("list_open_pulls", "get_pull", "get_pull_detail", "row_facts", "pull_files")


@pytest.fixture
def spy(local_mode, use_gateway):
    """The shipped invented GitHub, its open pull requests saved as the background sync saves
    them, and every call recorded from then on."""
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    assert background.run_once(force=True) == "synced"
    spy.reset()
    return spy


@pytest.fixture
def api(local_client, spy):
    """Signed in (automatically, as local mode does) as example-dev: may start Trio tests, may
    only view Loop and Nocturne."""
    return local_client


def get(client, path, expect=200, **params):
    response = client.get(API + path, params)
    assert response.status_code == expect, response.content
    assert response["Content-Type"] == "application/json"
    return response.json()


def pulls_of(data) -> list[str]:
    return [f"{row['repo']}#{row['number']}" for row in data["results"]]


# ---------------------------------------------------------------- the gate


def test_nobody_signed_in_gets_json_not_a_redirect(client):
    response = client.get(API + "pulls/")
    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"
    assert response["WWW-Authenticate"] == 'Bearer realm="osaid-review"'
    assert response["Cache-Control"] == "private, no-store"
    # the pages still redirect
    assert client.get("/runs/").status_code == 302


def test_someone_with_no_access_is_refused_in_json_and_signed_out(
    client, django_user_model, use_gateway
):
    from tests.conftest import make_gateway

    use_gateway(make_gateway())
    client.force_login(django_user_model.objects.create_user("someone"))
    response = client.get(API + "me/")
    assert response.status_code == 403 and response.json()["code"] == "access_denied"
    assert client.get(API + "me/").json()["code"] == "not_authenticated"


def test_an_outage_is_a_503_in_json(api, monkeypatch):
    def down(request):
        raise GitHubUnavailable("down")

    monkeypatch.setattr(middleware, "project_decisions", down)
    response = api.get(API + "pulls/")
    assert response.status_code == 503 and response.json()["code"] == "github_unavailable"


def test_the_root_names_every_endpoint(api):
    assert set(get(api, "")) == {"pulls", "runs", "autofills", "projects", "me"}


def test_only_the_pages_buttons_can_be_written(api):
    """POST where a page has a button (tests/test_api_writes.py); nothing is ever edited or
    deleted, and the objects themselves take no POST."""
    api.get("/strategies/")  # the CSRF cookie
    token = api.cookies["csrftoken"].value
    run = make_run(person("example-dev"))
    autofill = make_autofill(login="example-dev")
    everything = (
        "pulls/",
        "runs/",
        f"runs/{run.pk}/",
        "autofills/",
        f"autofills/{autofill.pk}/",
        "projects/",
        "projects/trio/",
        "me/",
    )
    for path in everything:
        for method in (api.put, api.patch, api.delete):
            response = method(
                API + path, {}, content_type="application/json", HTTP_X_CSRFTOKEN=token
            )
            assert response.status_code == 405, (method, path)
    for path in (f"runs/{run.pk}/", f"autofills/{autofill.pk}/", "projects/", "me/"):
        response = api.post(API + path, {}, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        assert response.status_code == 405, path
    # and without the token a session's write is refused before anything else
    assert api.post(API + "runs/", {}, content_type="application/json").status_code == 403


# ---------------------------------------------------------------- pull requests


def test_pull_requests_are_read_from_the_database_only(api, spy):
    data = get(api, "pulls/")
    assert data["count"] == PullRequest.objects.filter(state="open").count() > 3
    assert not [call for call in spy.calls if call[0] in PULL_READS]
    row = data["results"][0]
    assert row["url"] == f"/pr/{row['repo']}/{row['number']}/"
    assert row["github_url"] == f"https://github.com/{row['repo']}/pull/{row['number']}"
    assert "body" not in row and "etag" not in row
    stamps = [r["updated_at"] for r in data["results"]]
    assert stamps == sorted(stamps, reverse=True)


def test_pull_requests_come_in_pages(api):
    everything = get(api, "pulls/", page_size=200)
    first = get(api, "pulls/", page_size=2)
    assert len(first["results"]) == 2 and first["count"] == everything["count"]
    assert first["previous"] is None and "page=2" in first["next"]
    second = get(api, "pulls/", page_size=2, page=2)
    assert pulls_of(first) + pulls_of(second) == pulls_of(everything)[:4]
    get(api, "pulls/", 404, page=999)


def test_pull_request_filters(api):
    nocturne = get(api, "pulls/", project="nocturne", page_size=200)
    assert nocturne["count"] > 0
    assert {row["repo"] for row in nocturne["results"]} == {"nightscout/nocturne"}
    one = nocturne["results"][0]
    found = get(api, "pulls/", repo=one["repo"].upper(), number=one["number"])
    assert pulls_of(found) == [f"{one['repo']}#{one['number']}"]
    assert get(api, "pulls/", author=one["author_login"])["count"] >= 1
    assert get(api, "pulls/", state="closed")["count"] == 0
    drafts = get(api, "pulls/", draft="true", page_size=200)
    assert all(row["draft"] for row in drafts["results"])
    for bad in ({"state": "merged"}, {"draft": "maybe"}, {"project": "nope"}, {"scope": "x"}):
        assert get(api, "pulls/", 400, **bad)


def test_your_projects_are_those_whose_tests_you_may_start(api):
    yours = get(api, "pulls/", scope="yours", page_size=200)
    every = get(api, "pulls/", page_size=200)
    assert 0 < yours["count"] < every["count"]
    repos = {row["repo"] for row in yours["results"]}
    assert "nightscout/Trio" in repos and "nightscout/nocturne" not in repos
    switch(api, "another-example")  # Loop's
    theirs = {row["repo"] for row in get(api, "pulls/", scope="yours", page_size=200)["results"]}
    assert "LoopKit/Loop" in theirs and "nightscout/Trio" not in theirs


def test_scope_yours_follows_the_projects_you_chose(api):
    get(api, "me/")  # signs example-dev in
    user = User.objects.get(username="example-dev")
    save_yours_choices(user, {"loop": True, "trio": False})
    rows = get(api, "pulls/", scope="yours", page_size=200)["results"]
    repos = {row["repo"] for row in rows}
    assert "LoopKit/Loop" in repos and "nightscout/Trio" not in repos


def test_project_and_scope_yours_list_what_your_tabs_do(api):
    def repos(**params):
        return {row["repo"] for row in get(api, "pulls/", page_size=200, **params)["results"]}

    every = repos()
    user = User.objects.get(username="example-dev")
    save_repo_rule(user, "trio", RepoRule("exclude", ("jwoglom/TandemKit",)))
    for params in ({"project": "trio"}, {"scope": "yours"}):
        assert "nightscout/Trio" in repos(**params)
        assert "jwoglom/TandemKit" not in repos(**params)
    assert repos() == every
    save_repo_rule(user, "trio", RepoRule("only", ("LoopKit/Loop",)))
    assert repos(project="trio") == repos(scope="yours") == {"LoopKit/Loop"}


def test_scope_yours_has_its_own_choice_of_repositories(api):
    def repos(**params):
        return {row["repo"] for row in get(api, "pulls/", page_size=200, **params)["results"]}

    repos()
    user = User.objects.get(username="example-dev")
    save_repo_rule(user, "yours:trio", RepoRule("only", ("LoopKit/Loop",)))
    assert repos(scope="yours") == {"LoopKit/Loop"}
    assert "nightscout/Trio" in repos(project="trio")


def test_one_pull_request_has_its_description(api):
    row = get(api, "pulls/")["results"][0]
    one = get(api, f"pulls/{row['id']}/")
    assert one["id"] == row["id"] and "body" in one
    assert get(api, "pulls/999999/", 404)["code"] == "not_found"


def test_a_pull_request_of_a_repository_no_project_lists_is_not_there(api):
    from tests.follow_helpers import make_pull

    stranger = make_pull("someone-else/elsewhere", 1)
    get(api, f"pulls/{stranger.pk}/", 404)
    assert stranger.pk not in [row["id"] for row in get(api, "pulls/", page_size=200)["results"]]


# ---------------------------------------------------------------- runs


def test_runs_everyone_sees_and_their_filters(api):
    mine = make_run(person("example-dev"))
    theirs = make_run(person("another-example"), state=COMPLETED)
    data = get(api, "runs/")
    assert [row["id"] for row in data["results"]] == [theirs.pk, mine.pk]
    assert [row["id"] for row in get(api, "runs/", who="mine")["results"]] == [mine.pk]
    assert [row["id"] for row in get(api, "runs/", state="active")["results"]] == [mine.pk]
    assert get(api, "runs/", project="loop")["count"] == 0
    assert get(api, "runs/", project="trio/simulator")["count"] == 2
    assert get(api, "runs/", pull=mine.pull_id, number=mine.number)["count"] == 2
    get(api, "runs/", 400, state="nope")
    row = data["results"][1]
    assert row["url"] == f"/runs/{mine.pk}/" and row["requested_by"] == "example-dev"
    assert row["pull"]["repo"] == mine.repo and row["strategy_label"] == "Simulator test"


def test_one_run_says_what_was_asked_and_keeps_its_internals(api):
    run = make_run(
        person("example-dev"),
        driver_state={"secret": "x"},
        inputs={"raw": "y"},
        external_url="javascript:alert(1)",
    )
    one = get(api, f"runs/{run.pk}/")
    assert one["id"] == run.pk and one["external_url"] == "" and one["report_url"] is None
    assert "driver_state" not in one and "inputs" not in one
    assert {"options", "field_values", "instructions", "steps", "summary"} <= set(one)
    get(api, "runs/999999/", 404)


def test_a_run_read_asks_its_driver_when_the_saved_state_is_stale(api):
    """As the run page does: a run that ended while nobody looked is shown as ended."""
    with scripted() as (driver, _):
        driver.status = Status(state=COMPLETED, conclusion="failure")
        run = synced(make_run(person("example-dev"), state=QUEUED), 25)
        one = get(api, f"runs/{run.pk}/")
        assert one["state"] == COMPLETED and one["checked_at"] is not None
        assert driver.count("sync") == 1
        get(api, f"runs/{run.pk}/")  # just checked: not asked again
        assert driver.count("sync") == 1


def test_a_list_of_runs_asks_about_its_stale_active_runs(api):
    with scripted() as (driver, _):
        driver.status = Status(state=COMPLETED, conclusion="success")
        old = synced(make_run(person("example-dev"), make_pull(number=9301)), 90)
        fresh = synced(make_run(person("example-dev"), make_pull(number=9302)), 10)
        rows = {row["id"]: row for row in get(api, "runs/")["results"]}
        assert [call[1] for call in driver.calls if call[0] == "sync"] == [old.pk]
        assert rows[old.pk]["state"] == COMPLETED and rows[fresh.pk]["state"] == QUEUED


# ---------------------------------------------------------------- autofills


def test_autofills_are_their_owners_alone(api):
    mine = make_autofill(login="example-dev")
    theirs = make_autofill(login="another-example")
    data = get(api, "autofills/")
    assert [row["id"] for row in data["results"]] == [mine.pk]
    one = get(api, f"autofills/{mine.pk}/")
    assert one["url"] == mine.path and "pid" not in one and "trace" not in one
    get(api, f"autofills/{theirs.pk}/", 404)
    assert get(api, "autofills/", status="failed")["count"] == 0
    get(api, "autofills/", 400, status="nope")


# ---------------------------------------------------------------- projects and you


def test_projects_with_their_strategies_and_your_access(api):
    projects = get(api, "projects/")
    assert [p["key"] for p in projects] == [
        "trio",
        "loop",
        "nocturne",
        "rockit",
        "unifiedaid",
        "simulators",
    ]
    trio = projects[0]
    assert trio["may_start"] is True and trio["root"] == "nightscout/Trio"
    assert {"repo": "nightscout/Trio", "role": "root"} in trio["repos"]
    assert trio["access"] == [
        {"team": "nightscout/trio-codeowners"},
        {"repo": "nightscout/Trio", "permission": "write"},
    ]
    assert trio["strategies"] and trio["strategies"][0]["runners"]
    assert projects[1]["may_start"] is False and projects[1]["reason"]
    nocturne = get(api, "projects/nocturne/")["strategies"]
    assert [s["key"] for s in nocturne] == ["browser"]
    assert [r["key"] for r in nocturne[0]["runners"]] == ["actions", "local", "command"]
    assert get(api, "projects/simulators/")["strategies"] == []
    get(api, "projects/nope/", 404)


def test_me(api):
    me = get(api, "me/")
    assert me["login"] == "example-dev"
    assert me["projects"]["trio"]["may_start"] is True
    assert me["projects"]["loop"]["may_start"] is False
