"""Starting a run end to end: the form, the confirm step, the start, limits and the run page."""

import json
import re
from datetime import timedelta

import pytest
import responses
from django.test import Client
from django.utils import timezone

from github.fixtures import Identity
from osaid_review.localmode import LIVE_READ, REAL_SIGN_IN
from pulls.models import PullRequest
from runs import execution
from runs.models import AuditEvent, TestRun
from tests.conftest import _reload_urls, make_gateway
from tests.pulls_helpers import FORKS_ON, body, github_says, post, switch
from tests.runs_helpers import DEPLOYED, age

PR = "/pr/jwoglom/TandemKit/9004/"
FORM = PR + "testing/new/?project=trio&strategy=simulator"
TEST = PR + "test/"
START = PR + "test/start/"
BASE = {"project": "trio", "strategy": "simulator"}


def ask(client, path=TEST, **values):
    return post(client, path, **{**BASE, **values})


def start(client, **values):
    return ask(client, START, **values)


def only_run():
    return TestRun.objects.get()


def on_the_form_page(html: str) -> bool:
    """The strategy's own page (testing/new/), not the tab's list of tests."""
    return (
        '<div class="test-page stack">' in html
        and "<title>Trio · Simulator test: " in html
        and "data-test=" not in html
    )


# ---------------------------------------------------------------- the form on the page


def test_the_page_draws_the_selected_strategys_form_with_its_limits(local_client):
    html = body(local_client.get(FORM))
    assert '<form method="post" action="/pr/jwoglom/TandemKit/9004/test/"' in html
    assert 'name="f_agent_instructions"' in html and 'maxlength="10000"' in html
    assert 'name="f_pump" value="faketandem"' in html  # TandemKit offers the emulated pump
    assert "Review and start" in html
    assert "You have 6 of 6 Simulator tests left (6 every 6 hours)" in html
    assert "slots in use" not in html and "at once" not in html  # GitHub queues Actions runs
    assert 'data-show-if="{&quot;pump&quot;:[&quot;faketandem&quot;]}"' in html
    assert 'name="f_trio"' in html  # an "other" repository takes the Trio branch
    assert 'class="strategy-form run-card" id="form-s-trio-simulator">' in html  # not hidden
    assert '<p class="run-card-title">Trio · Simulator test</p>' in html


def test_the_trio_branch_is_not_offered_for_the_root_repository(local_client):
    html = body(
        local_client.get("/pr/nightscout/Trio/9001/testing/new/?project=trio&strategy=simulator")
    )
    assert 'name="f_pump" value="simulator"' in html
    assert 'name="f_trio"' not in html


def test_the_apps_own_pull_request_offers_every_pump(local_client):
    trio = "/pr/nightscout/Trio/9001/"
    html = body(local_client.get(trio + "testing/new/?project=trio&strategy=simulator"))
    for pump in ("simulator", "faketandem", "pod-dash", "pod-o5"):
        assert f'name="f_pump" value="{pump}"' in html, pump
    assert 'data-show-if="{&quot;pump&quot;:[&quot;faketandem&quot;]}"' in html  # Pump history
    response = post(
        local_client, trio + "test/start/", **BASE, f_pump="faketandem", f_pump_setup="walk"
    )
    assert response.status_code == 302
    assert only_run().inputs == {
        "trio": "https://github.com/nightscout/Trio/pull/9001",
        "app": "trio",
        "pump": "faketandem",
        "pump_setup": "walk",
    }


def test_a_submodule_other_than_tandemkit_offers_every_pump(local_client):
    switch(local_client, "another-example")  # write access to LoopKit/LoopWorkspace
    html = body(
        local_client.get("/pr/LoopKit/Loop/9010/testing/new/?project=loop&strategy=simulator")
    )
    for pump in ("simulator", "faketandem", "pod-dash", "pod-o5"):
        assert f'name="f_pump" value="{pump}"' in html, pump


def test_loops_test_runs_the_harness_in_its_loop_mode(local_client):
    """Shipped: Loop's strategy is the same harness with app = loop."""
    switch(local_client, "another-example")  # write access to LoopKit/LoopWorkspace
    html = body(
        local_client.get("/pr/LoopKit/Loop/9010/testing/new/?project=loop&strategy=simulator")
    )
    assert '<p class="run-card-title">Loop · Simulator test</p>' in html
    assert "LoopWorkspace branch" in html and "Trio branch" not in html
    assert 'name="f_pump" value="simulator"' in html
    loop = {"project": "loop", "strategy": "simulator"}
    response = post(local_client, "/pr/LoopKit/Loop/9010/test/start/", **loop, f_trio="dev")
    assert response.status_code == 302
    run = only_run()
    assert (run.project_key, run.strategy_key, run.role) == ("loop", "simulator", "other")
    assert run.inputs == {"app": "loop", "submodules": "LoopKit/Loop#9010", "trio": "dev"}
    assert run.label == "Simulator test"


def test_tandemkit_in_loop_also_runs_on_the_emulated_tandem_pump(local_client):
    switch(local_client, "another-example")
    html = body(local_client.get(PR + "testing/new/?project=loop&strategy=simulator"))
    assert '<input type="hidden" name="f_pump" value="faketandem">' in html
    response = post(local_client, START, project="loop", strategy="simulator")
    assert response.status_code == 302
    assert only_run().inputs == {
        "app": "loop",
        "submodules": "jwoglom/TandemKit#9004",
        "pump": "faketandem",
    }


def test_the_address_names_the_strategy_whose_form_the_page_draws(local_client, use_registry):
    use_registry(
        FORKS_ON
        + """
[projects.trio.strategies.quick]
label = "Quick check"
summary = "A short one."
runs_on = "Nearby"
typical_minutes = [2, 3]
max_per_user = 2
driver = "fake"
result = "osaid_review_result"
"""
    )

    def titled(path):
        html = body(local_client.get(path))
        return re.findall(r'class="strategy-form run-card" id="form-([^"]+)"', html)

    root = "/pr/nightscout/Trio/9001/testing/new/"
    assert titled(root + "?project=trio&strategy=simulator") == ["s-trio-simulator"]
    assert titled(root + "?project=trio&strategy=quick") == ["s-trio-quick"]
    # as older addresses wrote it
    assert titled(root + "?strategy=trio/quick") == ["s-trio-quick"]
    assert titled(root + "?project=trio&strategy=trio.quick") == ["s-trio-quick"]
    # the tab sends an older address of a strategy on to its form
    response = local_client.get(
        "/pr/nightscout/Trio/9001/testing/?project=trio&strategy=trio/quick"
    )
    assert response.status_code == 302
    assert response["Location"] == root + "?project=trio&strategy=trio%2Fquick"
    # a strategy that does not exist here is not found
    assert local_client.get(root + "?project=trio&strategy=none").status_code == 404
    # naming none: the tab, which lists them
    response = local_client.get(root + "?project=trio")
    assert response.status_code == 302
    assert response["Location"] == "/pr/nightscout/Trio/9001/testing/?project=trio"


# ---------------------------------------------------------------- the confirm page


def test_the_confirm_page_restates_everything_and_starts_nothing(local_client):
    response = ask(
        local_client,
        f_agent_instructions="1. Open settings\r\n2. Look",
        f_pump="faketandem",
        f_pump_setup="walk",
        f_agent_minutes="45",
        f_trio="feature/x",
    )
    assert response.status_code == 200
    html = body(response)
    assert not TestRun.objects.exists()
    for expected in (
        "Start this test?",
        "Trio · Simulator test",
        "Self-hosted macOS workers, through jwoglom/trio-test-harness",
        '<span title="jwoglom/TandemKit">jwoglom/TandemKit</span> #9004',
        "Settings screen: show time of last pump contact",
        "<dd>example-dev</dd>",
        '<span title="jwoglom/TandemKit">jwoglom/TandemKit</span> · last-contact-row',
        "Commit now",
        "Pump: Emulated Tandem pump",
        "Pump setup: Agent pairs it",
        "Agent time limit: 45 minutes",
        "Model: Sonnet 5.6",  # a field left at its default is still stated
        "Thinking level: Default",
        "Trio branch: feature/x",
        "Usually 30 to 90 minutes.",
    ):
        assert expected in html, expected
    assert "whatever the pull request" not in html  # the old head note is gone
    assert '<div class="pre">1. Open settings\n2. Look</div>' in html
    assert "Start test</button>" in html and "Back</button>" in html
    assert "This pull request comes from" not in html  # a team member's own branch: no warning


def test_with_no_instructions_the_page_says_the_agent_tests_what_the_pull_request_describes(
    local_client,
):
    html = body(ask(local_client))
    assert "(nothing extra: the agent tests what the pull request describes)" in html


def test_a_fork_and_a_first_time_contributor_get_the_warning(local_client, use_registry):
    use_registry(FORKS_ON)
    html = body(
        post(
            local_client,
            "/pr/nightscout/Trio/9002/test/",
            project="trio",
            strategy="simulator",
        )
    )
    assert "This pull request comes from a fork, by a first-time contributor." in html
    assert "builds and runs that person&#x27;s code on the machines named below" in html
    assert "Read the changes on GitHub before you continue." in html
    # the code is in someone's fork: whose, by owner; the full name is its title
    assert (
        '<span title="sample-contributor/Trio">sample-contributor&#x27;s fork</span>'
        " · history-filter-sheet"
    ) in html
    assert "sample-contributor/Trio</" not in html


def test_back_returns_to_the_form_with_every_choice_intact(local_client):
    response = ask(
        local_client,
        f_agent_instructions="check the row",
        f_pump="faketandem",
        f_pump_setup="walk",
        f_agent_minutes="45",
        f_trio="feature/x",
        back="1",
    )
    assert response.status_code == 200
    html = body(response)
    assert "Review and start" in html and "Start this test?" not in html
    assert on_the_form_page(html)
    assert "check the row</textarea>" in html
    assert '<input type="hidden" name="f_pump" value="faketandem">' in html  # TandemKit's only
    assert re.search(r'name="f_pump_setup" value="walk"[^>]* checked', html)
    assert re.search(r'name="f_agent_minutes" value="45"[^>]* checked', html)
    assert 'value="feature/x"' in html
    assert not TestRun.objects.exists()


def test_a_value_that_does_not_fit_goes_back_to_the_form_with_a_message(local_client):
    response = ask(local_client, f_agent_instructions="x" * 10001, f_trio="a..b")
    html = body(response)
    assert "Start this test?" not in html and "Review and start" in html
    assert on_the_form_page(html)
    assert "Ensure this value has at most 10000 characters" in html
    assert "A branch name uses letters, digits and . _ / - only" in html
    assert 'class="field-error"' in html
    assert not TestRun.objects.exists() and not AuditEvent.objects.exists()


def test_a_get_of_the_test_address_goes_back_to_the_pull_request(local_client):
    response = local_client.get(TEST)
    assert response.status_code == 302 and response["Location"] == PR + "testing/"


# ---------------------------------------------------------------- the start


def test_the_whole_flow_from_the_page_to_the_run_page(local_client):
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert "Tests of this pull request" in html and "Not tested yet." in html

    assert ask(local_client, f_agent_instructions="look").status_code == 200
    response = start(local_client, f_agent_instructions="look", outcome="broken")
    run = only_run()
    assert response.status_code == 302 and response["Location"] == f"/runs/{run.pk}/"

    assert (run.project_key, run.strategy_key) == ("trio", "simulator")
    assert run.state == "queued" and run.external_id == f"fake-{run.pk}" and run.external_url == ""
    assert (run.repo, run.number, run.role) == ("jwoglom/TandemKit", 9004, "other")
    assert run.requested_login == "example-dev" and run.requested_by.username == "example-dev"
    assert run.head_sha_at_request == PullRequest.objects.get().head_sha
    # TandemKit's pump is always the emulated Tandem one, which is not the field's default: sent
    assert run.inputs == {
        "submodules": "jwoglom/TandemKit#9004",
        "app": "trio",
        "agent_instructions": "look",
        "pump": "faketandem",
    }
    assert run.instructions == "look"
    assert [o["label"] for o in run.options][:6] == [
        "Pump",
        "Pump setup",
        "Pump history",
        "CGM",
        "Local Nightscout",
        "Devices",
    ]
    assert run.field_values["pump"] == "faketandem"
    assert run.driver_state["outcome"] == "broken"
    # the strategy as it was, driver and capabilities of the strategy itself
    snap = run.strategy_snapshot
    assert snap["driver"] == "github_workflow" and snap["result"] == "trio_harness"
    assert snap["capabilities"] == ["cancel", "steps"]
    assert snap["driver_config"]["repo"] == "jwoglom/trio-test-harness"
    assert snap["connection"] == "trio-harness" and snap["max_per_user"] == 6
    assert snap["limit_hours"] == 6
    # what executed it, and the mode it was started under
    assert run.driver_used == "fake" and run.local_mode == "offline"

    page = body(local_client.get(response["Location"]))
    for expected in (
        'Simulator test of <span title="jwoglom/TandemKit">jwoglom/TandemKit</span> '
        '<span class="muted mono">#9004</span></h1>',
        'href="https://github.com/jwoglom/TandemKit/pull/9004"',
        ">Queued<",
        "<span>Trio</span>",
        "<span>GitHub Actions</span>",
        "started by example-dev",
        'href="/pr/jwoglom/TandemKit/9004/?project=trio"',
        "What was asked",
        "Commit at start",
        "<dt>Pump</dt><dd>Emulated Tandem pump</dd>",
        '<div class="pre run-instructions" id="run-instructions" data-clamp>look</div>',
        "<strong>Fake run.</strong> A local stand-in played it, not the strategy&#x27;s own",
    ):
        assert expected in page, expected
    assert "Full log" not in page  # the stand-in has no log

    # the pull request page now lists it
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert f'href="/runs/{run.pk}/"' in html and "Queued" in html
    assert "You have 5 of 6 Simulator tests left (6 every 6 hours)" in body(local_client.get(FORM))


def test_a_run_moves_through_its_states_and_the_page_follows(local_client):
    start(local_client)
    run = only_run()
    seen = []
    while run.is_active:
        execution.advance(run)
        run.refresh_from_db()
        seen.append(run.state)
    assert seen[0] == "in_progress" and seen[-1] == "completed" and run.conclusion == "success"
    assert run.started_at is not None and run.completed_at is not None
    page = body(local_client.get(run.path))
    assert ">Finished<" in page and "Upload run" in page and "Validate inputs" in page
    # a run that finished is not a duplicate of the next one
    assert start(local_client).status_code == 302
    assert TestRun.objects.count() == 2


def test_an_outcome_of_failed_ends_in_a_failed_run(local_client):
    start(local_client, outcome="failed")
    run = only_run()
    for _ in range(10):
        if run.is_active:
            execution.advance(run)
            run.refresh_from_db()
    assert (run.state, run.conclusion) == ("completed", "failure")
    assert ">Failed<" in body(local_client.get(run.path))


def test_a_refused_start_is_kept_as_could_not_start_and_does_not_count(local_client):
    response = start(local_client, outcome="could-not-start")
    run = only_run()
    assert response["Location"] == run.path
    assert run.state == "start_failed" and run.external_id == ""
    assert run.failure_reason == "GitHub answered 422. Nothing ran."
    page = body(local_client.get(run.path))
    assert "Could not start." in page and page.count("Nothing ran.") == 1
    assert 'href="/pr/jwoglom/TandemKit/9004/?project=trio"' in page
    # it uses none of the day's starts
    assert "You have 6 of 6 Simulator tests left (6 every 6 hours)" in body(local_client.get(FORM))
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert ">Could not start<" in html  # in the table of tests of this pull request


def test_a_driver_that_raises_leaves_a_could_not_start_run(local_client, monkeypatch):
    def broken(self, run, inputs):
        raise RuntimeError("secret-looking details must not reach the page")

    monkeypatch.setattr("drivers.fake.FakeDriver.start", broken)
    start(local_client)
    run = only_run()
    assert run.state == "start_failed"
    assert "secret-looking" not in run.failure_reason
    assert "secret-looking" not in body(local_client.get(run.path))


def test_every_start_is_recorded_with_who_what_and_the_exact_inputs(local_client):
    start(local_client, f_agent_instructions="look", f_agent_minutes="15")
    run = only_run()
    event = AuditEvent.objects.get()
    assert (event.action, event.login) == ("start", "example-dev")
    assert (event.project_key, event.strategy_key) == ("trio", "simulator")
    assert event.run == run and (event.repo, event.number) == ("jwoglom/TandemKit", 9004)
    assert event.pull == run.pull  # linked to the saved pull request
    assert event.inputs == run.inputs and event.inputs["agent_minutes"] == "15"


# ---------------------------------------------------------------- the outcome field: offline only


def test_the_outcome_field_is_on_the_confirm_page_offline_with_the_stand_in(local_client):
    html = body(ask(local_client))
    assert 'name="outcome"' in html and "Outcome of this fake run" in html
    for label in ("Works", "Broken", "Inconclusive", "No verdict", "Failed", "Could not start"):
        assert f">{label}</option>" in html
    # a value that is not one of them is not kept
    start(local_client, outcome="; drop table")
    assert "outcome" not in only_run().driver_state
    assert only_run().driver_used == "fake"  # offline: the stand-in, whatever the runner names


def test_offline_keeps_the_outcome_it_is_asked_for(local_client):
    start(local_client, outcome="broken")
    run = only_run()
    assert run.driver_state["outcome"] == "broken" and run.stand_in


def test_outside_local_mode_there_is_no_outcome_field_and_one_sent_anyway_is_not_kept(
    client, gateway, use_registry, django_user_model
):
    use_registry(DEPLOYED)
    client.force_login(django_user_model.objects.create(username="someone"))
    data = {"project": "demo", "strategy": "s"}
    response = client.post(TEST, data)
    assert response.status_code == 200 and 'name="outcome"' not in body(response)
    client.post(START, {**data, "outcome": "failed"})
    run = only_run()
    assert "outcome" not in run.driver_state and run.local_mode == ""
    assert run.driver_used == "fake"  # the strategy's own driver, here the second one
    assert "Fake run." not in body(client.get(run.path))


# ---------------------------------------------------------------- real GitHub data: real runs

# Wherever the GitHub data is real (live-read, real sign-in) a start is real: the runner's own
# driver dispatches it, and there is no outcome field and no stand-in. The invented gateway stands
# in for GitHub's reads and `responses` for its API, so nothing reaches the network, and the
# token is an invented one in the settings, so the GitHub CLI is never asked.
HARNESS = "https://api.github.com/repos/jwoglom/trio-test-harness"
DISPATCH = f"{HARNESS}/actions/workflows/trio-e2e-tandemkit.yml/dispatches"
TOKEN = "invented-test-token"
REAL_BANNER = "This starts a real run on GitHub Actions</strong>, on real machines"


class WithAccount:
    def __init__(self, inner, login="example-token-account"):
        self.inner, self.login = inner, login

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def token_login(self):
        return self.login


def team_gateway():
    return make_gateway(**{"example-dev": Identity(teams={"nightscout/trio-codeowners"})})


@pytest.fixture
def github():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture(params=[LIVE_READ, REAL_SIGN_IN])
def real_data(request, settings, db, use_gateway, django_user_model):
    """A browser signed in as example-dev to a copy of the app with real GitHub data: live-read
    (signed in automatically), or real sign-in (signed in by GitHub, here by force_login)."""
    settings.GITHUB_TOKEN = TOKEN
    settings.LOCAL_GITHUB_AUTH = ""  # the token above, never the GitHub CLI's
    use_gateway(WithAccount(team_gateway()))
    if request.param == LIVE_READ:
        request.getfixturevalue("local_mode")(LIVE_READ)
        yield Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        return
    settings.DEBUG = True
    settings.ALLOWED_HOSTS = ["localhost"]
    settings.LOCAL_MODE = REAL_SIGN_IN
    _reload_urls()
    browser = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
    browser.force_login(django_user_model.objects.create(username="example-dev"))
    yield browser
    settings.LOCAL_MODE = None
    _reload_urls()


def test_real_data_has_no_strip_on_any_page_but_the_confirm_page_says_starts_are_real(real_data):
    for path in ("/", "/runs/", PR + "testing/?project=trio"):
        html = body(real_data.get(path))
        assert 'class="strip' not in html and "Local:" not in html, path
        assert "starts real runs on real machines" not in html, path
    html = body(real_data.get(FORM))
    assert "Review and start" in html  # GitHub Actions is offered, and can be started


def test_real_data_confirms_a_real_github_actions_run_with_no_outcome_field(real_data, settings):
    html = body(ask(real_data))
    assert REAL_BANNER in html
    if settings.LOCAL_MODE == LIVE_READ:  # started as the personal token's account, named
        assert 'class="mono">example-token-account</span>' in html
    else:  # through the strategy's own connection
        assert "through the strategy's own connection" in html
    assert 'name="outcome"' not in html and execution.OUTCOME_LABEL not in html
    assert "stand-in" not in html
    assert not TestRun.objects.exists()  # the confirm page starts nothing


def test_real_data_starts_github_actions_with_its_real_driver_and_fakes_nothing(
    real_data, settings, github
):
    github.post(
        DISPATCH,
        json={
            "workflow_run_id": 901,
            "run_url": f"{HARNESS}/actions/runs/901",
            "html_url": "https://github.com/jwoglom/trio-test-harness/actions/runs/901",
        },
    )
    response = start(real_data, outcome="broken")  # an outcome sent anyway is not kept
    run = only_run()
    assert response.status_code == 302 and response["Location"] == run.path
    assert (run.state, run.driver_used, run.external_id) == ("queued", "github_workflow", "901")
    assert not run.stand_in and "outcome" not in run.driver_state
    assert run.local_mode == settings.LOCAL_MODE
    (dispatch,) = [c for c in github.calls if c.request.method == "POST"]
    assert dispatch.request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(dispatch.request.body)["inputs"]["submodules"] == "jwoglom/TandemKit#9004"


def test_real_data_banner_copes_with_a_token_that_cannot_be_looked_up(
    local_client, local_mode, use_gateway, settings
):
    from github import GitHubUnavailable

    class Down(WithAccount):
        def token_login(self):
            raise GitHubUnavailable("down")

    settings.GITHUB_TOKEN = TOKEN
    use_gateway(Down(team_gateway()))
    local_mode(LIVE_READ)
    html = body(ask(local_client))
    assert REAL_BANNER + ", as the account your GitHub token belongs to" in html


def test_offline_says_nothing_about_a_real_run(local_client, use_gateway):
    use_gateway(WithAccount(team_gateway()))
    html = body(ask(local_client))
    assert "This starts a real run" not in html and "example-token-account" not in html
    assert 'name="outcome"' in html  # the stand-in runs it, and asks how it should end


# ---------------------------------------------------------------- limits


def test_github_actions_has_no_limit_on_how_many_run_at_once(local_client):
    """GitHub queues Actions runs itself: three going, a fourth still starts."""
    for minutes in ("15", "30", "45"):
        assert start(local_client, f_agent_minutes=minutes).status_code == 302
    assert TestRun.objects.filter(state="queued").count() == 3
    html = body(local_client.get(FORM))
    assert "Busy:" not in html and "slots in use" not in html
    assert not re.search(r'data-blocked="[^"]*actions[^"]*"', html)
    assert start(local_client, f_agent_minutes="60").status_code == 302
    assert TestRun.objects.count() == 4


def test_a_finished_run_on_this_computer_frees_it(local_client, settings):
    settings.LOCAL_RUNS = True
    start(local_client, runner="local", f_agent_minutes="15")
    assert start(local_client, runner="local", f_agent_minutes="45").status_code == 429
    run = TestRun.objects.get()
    while run.is_active:
        execution.advance(run)
        run.refresh_from_db()
    assert start(local_client, runner="local", f_agent_minutes="45").status_code == 302


def test_the_personal_limit_names_the_time_the_next_start_opens(local_client, use_registry):
    use_registry(FORKS_ON.replace("max_per_user = 6", "max_per_user = 2"))
    start(local_client, f_agent_minutes="15")
    start(local_client, f_agent_minutes="45")
    first = TestRun.objects.order_by("id").first()
    age(first, hours=2)
    response = start(local_client, f_agent_minutes="60")
    assert response.status_code == 429
    first.refresh_from_db()
    when = (first.created_at + timedelta(hours=6)).strftime("%H:%M")
    assert (
        f"You have started 2 Simulator tests in the last 6 hours. "
        f"Your next one is available at {when}."
    ) in body(response)
    assert on_the_form_page(body(response))  # the refusal redraws the strategy's form
    assert TestRun.objects.count() == 2
    html = body(local_client.get(FORM))
    assert "You have 0 of 2 Simulator tests left (2 every 6 hours)" in html
    assert re.search(r'data-blocked="actions" disabled>Review and start', html)
    # once the oldest is more than 6 hours old it no longer counts
    age(first, hours=7)
    assert start(local_client, f_agent_minutes="60").status_code == 302


def test_a_run_from_before_limit_hours_still_has_its_page_and_the_form_still_counts(local_client):
    response = start(local_client, f_agent_instructions="look")
    run = only_run()
    old = {
        k: v for k, v in run.strategy_snapshot.items() if k not in ("max_per_user", "limit_hours")
    }
    run.strategy_snapshot = {**old, "max_per_user_per_day": 6}
    run.save()
    page = body(local_client.get(response["Location"]))
    assert 'Simulator test of <span title="jwoglom/TandemKit">jwoglom/TandemKit</span>' in page
    assert "<span>GitHub Actions</span>" in page
    # the form counts by the registry's runner, not by the old snapshot
    assert "You have 5 of 6 Simulator tests left (6 every 6 hours)" in body(local_client.get(FORM))


def test_the_personal_limit_is_per_person_and_per_strategy_and_ignores_starts_that_failed(
    local_client, use_registry
):
    use_registry(FORKS_ON.replace("max_per_user = 6", "max_per_user = 1"))
    start(local_client, outcome="could-not-start")
    assert start(local_client, f_agent_minutes="15").status_code == 302  # the failed one is free
    assert start(local_client, f_agent_minutes="45").status_code == 429
    switch(local_client, "sample-contributor")  # someone else has their own allowance
    assert start(local_client, f_agent_minutes="45").status_code == 302


def test_the_same_pull_request_with_the_same_options_is_not_started_twice(
    local_client, use_registry
):
    use_registry(FORKS_ON)
    start(local_client, f_agent_instructions="look", f_agent_minutes="15")
    run = only_run()
    for path in (TEST, START):
        response = ask(local_client, path, f_agent_instructions="look", f_agent_minutes="15")
        assert response.status_code == 409
        html = body(response)
        assert "This pull request is already being tested this way, with these options." in html
        assert f'<a href="{run.path}">Open that run.</a>' in html
        assert "Start test</button>" not in html and "Back</button>" in html
    assert TestRun.objects.count() == 1
    assert AuditEvent.objects.filter(action="start_refused").count() == 1
    # other options, or another pull request, are other tests
    assert start(local_client, f_agent_instructions="look", f_agent_minutes="45").status_code == 302
    assert (
        post(
            local_client,
            "/pr/nightscout/Trio/9001/test/start/",
            project="trio",
            strategy="simulator",
            f_agent_instructions="look",
            f_agent_minutes="15",
        ).status_code
        == 302
    )


def test_a_value_left_at_its_default_is_the_same_option_as_one_not_given(local_client):
    start(local_client)
    # TandemKit's one pump, given or not, and the time limit's default
    assert start(local_client, f_pump="faketandem", f_agent_minutes="30").status_code == 409


def test_tandemkit_cannot_be_tested_on_the_pump_simulator(local_client):
    html = body(local_client.get(FORM))
    assert '<input type="hidden" name="f_pump" value="faketandem">' in html
    assert 'name="f_pump" value="simulator"' not in html
    assert "the only choice for this repository" in html
    response = start(local_client, f_pump="simulator")  # a crafted post
    assert response.status_code == 200 and "Select a valid choice" in body(response)
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- the lists of tests


def test_the_latest_test_and_the_table_say_what_ran_and_if_the_pull_request_moved_on(
    local_client, use_registry, monkeypatch
):
    use_registry(
        FORKS_ON
        + """
[projects.trio.strategies.quick]
label = "Quick check"
summary = "A short one."
runs_on = "Nearby"
typical_minutes = [2, 3]
max_per_user = 5
driver = "fake"
result = "osaid_review_result"
"""
    )
    start(local_client)
    run = only_run()
    listing = body(local_client.get("/p/trio/"))
    assert f'href="{run.path}"' in listing and ">Queued<" in listing
    assert '<span class="muted">Simulator test</span>' in listing  # two strategies: say which
    assert "newer commits" not in listing
    github_says(monkeypatch, "jwoglom/TandemKit", 9004, head_sha="f" * 40)  # a push
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert html.count("newer commits") >= 1
    assert '<th scope="col">Result</th>' in html


def test_a_project_with_one_strategy_does_not_repeat_its_name_in_the_list(local_client):
    start(local_client)
    run = only_run()
    cell = body(local_client.get("/p/trio/")).split(run.path)[1].split("</div>")[0]
    assert "Simulator test" not in cell


# ---------------------------------------------------------------- the run page


def test_the_run_page_escapes_what_came_from_outside(local_client):
    start(local_client, f_agent_instructions="<script>alert(1)</script> & <b>x</b>")
    run = only_run()
    TestRun.objects.filter(pk=run.pk).update(title="<img src=x onerror=alert(2)>")
    page = body(local_client.get(run.path))
    assert "<script>alert(1)" not in page and "<img src=x" not in page and "<b>x</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;x&lt;/b&gt;" in page


def test_the_full_log_link_only_for_an_https_address(local_client):
    start(local_client)
    run = only_run()
    TestRun.objects.filter(pk=run.pk).update(external_url="https://example.org/runs/1")
    page = body(local_client.get(run.path))
    assert (
        '<a class="run-log" href="https://example.org/runs/1" target="_blank" '
        'rel="noopener noreferrer">Full log on GitHub ↗</a>' in page
    )
    TestRun.objects.filter(pk=run.pk).update(external_url="javascript:alert(1)")
    assert "Full log" not in body(local_client.get(run.path))


def test_a_run_that_does_not_exist_is_a_404(local_client):
    assert local_client.get("/runs/999/").status_code == 404


def test_a_run_still_shows_when_its_strategy_is_gone_from_the_config(local_client, use_registry):
    start(local_client)
    run = only_run()
    from tests.pulls_helpers import SHIPPED_CONFIG

    use_registry(SHIPPED_CONFIG.read_text().split("[projects.trio.strategies.simulator]")[0])
    page = body(local_client.get(run.path))
    assert "Simulator test of" in page and "What was asked" in page
    assert '<span class="tag">retired</span>' in page


def test_a_run_without_steps_or_a_log_still_has_a_coherent_page(local_client):
    start(local_client)
    run = only_run()
    TestRun.objects.filter(pk=run.pk).update(
        steps=[], strategy_snapshot={**run.strategy_snapshot, "capabilities": []}
    )
    page = body(local_client.get(run.path))
    # no step list (it is the strategy's capability); the page still says where the run is
    assert 'class="steps"' not in page and "Waiting for a free machine" in page
    assert "What was asked" in page


def test_the_run_is_open_to_anyone_signed_in_to_read(local_client):
    start(local_client)
    run = only_run()
    switch(local_client, "another-example")
    assert local_client.get(run.path).status_code == 200


def test_a_pull_request_that_closed_since_the_page_was_drawn_is_refused(local_client, monkeypatch):
    ask(local_client)  # saves the pull request
    PullRequest.objects.update(state="closed")
    github_says(monkeypatch, "jwoglom/TandemKit", 9004, state="closed")
    from datetime import timedelta as td  # keep the saved copy trusted as it is

    PullRequest.objects.update(seen_at=timezone.now() + td(hours=1))
    response = start(local_client)
    assert response.status_code == 400
    html = body(response)
    assert "This pull request is closed." in html
    assert "Review and start" not in html
    assert not TestRun.objects.exists()
    refusal = AuditEvent.objects.get(action="start_refused")
    assert refusal.detail == "This pull request is closed. No new tests can be started."
