"""Security requirements 2, 4, 9, 10, 12 and 13 (plan section 8) and acceptance tests 11, 12, 13:
everything a request says is checked on the server, and nothing in it chooses the backend."""

import json
from datetime import UTC, datetime, timedelta

import drivers
from accounts import access, session_token
from drivers import Started
from github import get_gateway
from runs.models import AuditEvent, TestRun
from tests.pulls_helpers import (
    FORKS_ON,
    PRIVATE_FORKS_ON,
    PRIVATE_WITH_SECOND_STRATEGY,
    WITH_ALL_STRATEGIES,
    WITH_SECOND_STRATEGY,
    body,
    listed_tests,
    post,
    switch,
)
from tests.runs_helpers import DEPLOYED

PR = "/pr/jwoglom/TandemKit/9004/"
PRIVATE_PR = "/pr/example-org/private-kit/3/"  # in an invented private repository
BASE = {"project": "trio", "strategy": "simulator"}


def start(client, path=PR, **data):
    return post(client, path + "test/start/", **{**BASE, **data})


def ask(client, path=PR, **data):
    return post(client, path + "test/", **{**BASE, **data})


def refusals():
    return list(AuditEvent.objects.filter(action="start_refused"))


# ---------------------------------------------------------------- requirement 3, 9


def test_starting_is_a_post_with_a_csrf_token(local_client):
    assert local_client.get(PR + "test/start/").status_code == 405
    assert local_client.put(PR + "test/start/", BASE).status_code in (403, 405)
    for path in ("test/", "test/start/"):
        assert local_client.post(PR + path, BASE).status_code == 403  # no token
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- requirement 4


def test_a_crafted_post_cannot_add_an_input_or_choose_the_backend(local_client):
    start(
        local_client,
        f_agent_minutes="15",
        post_comment="true",
        cherry_pick="abc",
        f_post_comment="true",
        f_cherry_pick="abc",
        trio="https://example.org/evil",  # an input the strategy sets itself
        submodules="evil/repo#1",
        repo="evil/backend",
        workflow="evil.yml",
        ref="evil",
        connection="other",
        driver="github_workflow",
        inputs='{"x": "y"}',
        number="1",
        owner="evil",
        driver_used="nothing",
        state="completed",
    )
    run = TestRun.objects.get()
    assert run.inputs == {
        "submodules": "jwoglom/TandemKit#9004",
        "app": "trio",
        "agent_minutes": "15",
        "pump": "faketandem",  # TandemKit's only pump
    }
    assert (run.repo, run.number) == ("jwoglom/TandemKit", 9004)  # the saved pull request's
    assert run.state == "queued" and run.driver_used == "fake"
    config = run.strategy_snapshot["driver_config"]
    assert config["repo"] == "jwoglom/trio-test-harness" and "workflow" not in config
    assert config["workflows"]["faketandem"]["file"] == "trio-e2e-tandemkit.yml"
    assert config["ref"] == "main" and run.strategy_snapshot["connection"] == "trio-harness"
    text = json.dumps([run.inputs, run.field_values, run.options, run.driver_state])
    assert "evil" not in text and "post_comment" not in text and "cherry_pick" not in text


def test_a_strategy_key_of_one_project_does_not_work_in_another(local_client, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    for data in (
        {"project": "loop", "strategy": "simulator"},  # trio's strategy, loop's key
        {"project": "trio", "strategy": "check"},  # loop's strategy, trio's key
        {"project": "nocturne", "strategy": "simulator"},
        {"project": "nothing", "strategy": "simulator"},
        {"project": "", "strategy": ""},
        {"project": "trio", "strategy": "trio/simulator"},
        {"project": "trio.simulator", "strategy": ""},
    ):
        response = post(local_client, PR + "test/start/", **data)
        assert response.status_code == 400, data
    assert not TestRun.objects.exists()
    assert len(refusals()) == 7


def test_a_strategy_that_does_not_apply_to_the_repositorys_role_is_refused(
    local_client, use_registry
):
    use_registry(
        FORKS_ON
        + """
[projects.trio.strategies.rootonly]
label = "Root only"
summary = "Only the main repository."
runs_on = "Elsewhere"
typical_minutes = [1, 2]
max_per_user = 1
driver = "fake"
result = "osaid_review_result"
only_roles = ["root"]
"""
    )
    # TandemKit is not Trio's root: nothing on the page offers it, and a crafted post is refused
    assert (
        post(local_client, PR + "test/start/", project="trio", strategy="rootonly").status_code
        == 400
    )
    assert (
        post(
            local_client,
            "/pr/nightscout/Trio/9001/test/start/",
            project="trio",
            strategy="rootonly",
        ).status_code
        == 302
    )


# ---------------------------------------------------------------- requirement 2


def test_a_person_who_cannot_start_in_a_project_cannot_by_crafting_a_request(
    local_client, use_registry
):
    use_registry(WITH_SECOND_STRATEGY)
    switch(local_client, "another-example")  # may start Loop tests, not Trio
    path = "/pr/loopandlearn/OmnipodKit/9005/"
    response = post(local_client, path + "test/start/", **BASE)
    assert response.status_code == 403
    assert "You cannot start Trio tests." in body(response)
    assert post(local_client, path + "test/", **BASE).status_code == 403
    assert not TestRun.objects.exists()
    events = refusals()
    assert len(events) == 2 and {e.login for e in events} == {"another-example"}
    assert {(e.project_key, e.repo) for e in events} == {("trio", "loopandlearn/OmnipodKit")}
    # and in the project they may, the same request works
    ok = post(local_client, path + "test/start/", project="loop", strategy="check")
    assert ok.status_code == 302
    assert TestRun.objects.get().project_key == "loop"


def test_a_person_who_may_start_nowhere_cannot_start(local_client):
    # sign-in itself refuses them: the gate answers before any of this
    switch(local_client, "no-access-example")
    assert local_client.post(PR + "test/start/", BASE).status_code in (302, 403)
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- requirement 12, acceptance 12


def test_12_the_owner_of_a_fork_with_no_access_to_the_original_cannot_start_a_test(
    local_client, use_registry
):
    use_registry(WITH_ALL_STRATEGIES)
    path = "/pr/example-dev/nocturne/3/"  # example-dev owns this fork: admin there, read upstream
    html = body(local_client.get(path + "testing/?project=nocturne"))
    # the browser test's form can be read; the invented check has nothing to fill in
    assert listed_tests(html) == [
        ("nocturne/browser", True, False),
        ("nocturne/check", False, False),
    ]
    form = body(local_client.get(path + "testing/new/?project=nocturne&strategy=check"))
    assert 'class="strategy-form' not in form and "Owning this fork does not count." in form
    form = body(local_client.get(path + "testing/new/?project=nocturne&strategy=browser"))
    assert "Owning this fork does not count." in form and "Review and start" not in form
    assert "Owning this fork does not count." in html
    data = {"project": "nocturne", "strategy": "check"}
    for suffix in ("test/", "test/start/"):
        response = post(local_client, path + suffix, **data)
        assert response.status_code == 403
        assert "Owning this fork does not count." in body(response)
    assert not TestRun.objects.exists()
    assert len(refusals()) == 2 and all("Owning this fork" in e.detail for e in refusals())
    # someone with write access to the original may start a test of the same pull request
    switch(local_client, "sample-contributor")
    assert post(local_client, path + "test/start/", **data).status_code == 302
    run = TestRun.objects.get()
    assert (run.repo, run.number) == ("example-dev/nocturne", 3)


def test_the_project_decides_not_the_repository_the_pull_request_is_in(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    # example-dev owns example-dev/Trio too, but may start Trio tests because of the team
    path = "/pr/example-dev/Trio/12/"
    assert start(local_client, path).status_code == 302
    switch(local_client, "another-example")  # not in the team
    assert start(local_client, path).status_code == 403


# ---------------------------------------------------------------- acceptance 11


def test_11_a_pull_request_in_a_fork_sends_the_forks_own_repository_and_number(
    local_client, use_registry, monkeypatch
):
    use_registry(PRIVATE_FORKS_ON)
    sent = []
    real = drivers.get_driver("fake").start

    def spy(run, inputs):
        sent.append(dict(inputs))
        return real(run, inputs)

    monkeypatch.setattr(drivers.get_driver("fake"), "start", spy)
    assert start(local_client, "/pr/example-dev/Trio/12/").status_code == 302
    assert sent == [{"trio": "https://github.com/example-dev/Trio/pull/12", "app": "trio"}]
    run = TestRun.objects.get()
    assert (run.repo, run.number, run.role, run.is_fork) == ("example-dev/Trio", 12, "root", False)
    # a fork of an "other" repository sends the fork's name to the submodules input
    switch(local_client, "sample-contributor")
    # (that fork is private and the strategy lists only the original: refused)
    assert start(local_client, "/pr/sample-contributor/private-kit/7/").status_code == 403


# ---------------------------------------------------------------- requirement 13, acceptance 13


def test_13_a_private_repository_is_never_sent_to_a_strategy_that_does_not_list_it(
    local_client, use_registry
):
    use_registry(PRIVATE_WITH_SECOND_STRATEGY)
    switch(local_client, "another-example")
    # someone who cannot read the private repository on GitHub is not told it exists
    response = post(local_client, PRIVATE_PR + "test/start/", project="loop", strategy="check")
    assert response.status_code == 404
    get_gateway().identities["another-example"].permissions["example-org/private-kit"] = "read"
    switch(local_client, "example-dev")  # (a new sign-in asks GitHub again)
    switch(local_client, "another-example")
    # a Loop person who can read it may start Loop's strategy, which does not list it
    response = post(local_client, PRIVATE_PR + "test/start/", project="loop", strategy="check")
    assert response.status_code == 403
    assert "cannot read this private repository" in body(response)
    assert (
        post(local_client, PRIVATE_PR + "test/", project="loop", strategy="check").status_code
        == 403
    )
    assert not TestRun.objects.exists()
    # the strategy that does list it takes it
    switch(local_client, "example-dev")
    assert start(local_client, PRIVATE_PR).status_code == 302
    assert TestRun.objects.get().repo == "example-org/private-kit"


def test_13_a_private_fork_is_another_repository_the_list_does_not_name(local_client, use_registry):
    use_registry(PRIVATE_FORKS_ON)
    switch(local_client, "sample-contributor")
    response = start(local_client, "/pr/sample-contributor/private-kit/7/")
    assert response.status_code == 403
    text = body(response)
    assert "The Simulator test on GitHub Actions cannot read this private repository" in text


# ---------------------------------------------------------------- requirement 10


class Recorder:
    """A driver that keeps everything it is given."""

    key = "recorder"
    label = "Recorder"
    executes = True
    runs_here = False
    capabilities = frozenset({"steps"})
    config_keys: dict[str, bool] = {}
    needs_connection = False

    def __init__(self):
        self.calls = []

    def validate(self, strategy, runner):
        return None

    def start(self, run, inputs):
        self.calls.append(
            {
                "inputs": dict(inputs),
                "state": dict(run.driver_state),
                "snapshot": dict(run.strategy_snapshot),
                "fields": {
                    f: getattr(run, f) for f in ("pk", "created_at", "project_key", "strategy_key")
                },
            }
        )
        return Started(external_id="r-1")

    def sync(self, run):
        raise NotImplementedError

    def cancel(self, run):
        raise NotImplementedError

    def artifacts(self, run):
        raise NotImplementedError


def test_no_session_token_reaches_a_driver_or_a_run(
    client, gateway, use_registry, django_user_model, monkeypatch
):
    recorder = Recorder()
    monkeypatch.setitem(drivers.base._DRIVERS, "recorder", recorder)
    use_registry(DEPLOYED.replace('driver = "fake"', 'driver = "recorder"'))
    secret = "gho_this-is-the-users-github-token"
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    # The token as real sign-in keeps it: encrypted in the session, readable through user_token
    session = client.session
    session_token.store(session, secret, datetime.now(UTC) + timedelta(hours=1))
    session.save()
    ciphertext = session[session_token.SESSION_KEY]["token"]
    session_key = session.session_key
    seen = []
    real_user_token = access.user_token

    def spying_user_token(request, **kwargs):
        seen.append(real_user_token(request, **kwargs))
        return seen[-1]

    monkeypatch.setattr("accounts.access.user_token", spying_user_token)

    data = {"project": "demo", "strategy": "s", "f_note": "hello"}
    assert client.post(PR + "test/", data).status_code == 200
    assert client.post(PR + "test/start/", data).status_code == 302
    run = TestRun.objects.get()
    assert run.driver_used == "recorder" and len(recorder.calls) == 1

    everything = json.dumps(recorder.calls, default=str)
    everything += json.dumps(
        [run.inputs, run.options, run.field_values, run.driver_state, run.strategy_snapshot]
    )
    everything += json.dumps(list(AuditEvent.objects.values("inputs", "detail")))
    assert secret not in everything and session_key not in everything
    assert ciphertext not in everything
    assert secret in seen  # the app did read it, for the access check, and for nothing else
    assert "csrf" not in everything.lower()
    # what the driver did get: the run's own facts and the inputs
    assert recorder.calls[0]["inputs"] == {"extra": "jwoglom/TandemKit#9004", "note": "hello"}


def test_the_driver_gets_the_snapshot_the_run_page_is_built_from(
    client, gateway, use_registry, django_user_model, monkeypatch
):
    recorder = Recorder()
    monkeypatch.setitem(drivers.base._DRIVERS, "recorder", recorder)
    use_registry(DEPLOYED.replace('driver = "fake"', 'driver = "recorder"'))
    client.force_login(django_user_model.objects.create(username="someone"))
    client.post("/pr/nightscout/Trio/9001/test/start/", {"project": "demo", "strategy": "s"})
    call = recorder.calls[0]
    assert call["inputs"] == {"url": "https://github.com/nightscout/Trio/pull/9001"}
    assert set(call["snapshot"]) >= {"driver_config", "connection", "result"}
    assert call["fields"]["project_key"] == "demo"


# ---------------------------------------------------------------- the confirm page is not trusted


def test_the_start_is_checked_again_whatever_the_confirm_page_said(local_client, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    # confirm as someone who may, then the same request replayed by someone who may not
    assert ask(local_client).status_code == 200
    switch(local_client, "another-example")
    assert start(local_client).status_code == 403
    switch(local_client, "example-dev")
    # and an invalid value slipped past the confirm page is refused at the start
    response = start(local_client, f_trio="a..b")
    assert "A branch name uses letters" in body(response)
    assert not TestRun.objects.exists()
    assert "do not fit the form" in refusals()[0].detail
