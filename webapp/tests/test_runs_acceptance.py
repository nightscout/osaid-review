"""Extensibility acceptance tests (plan section 10), the start halves: 3 (form and validation),
4, 5 and 6. Tests 11, 12 and 13 are in test_runs_security.py."""

import re
from pathlib import Path

import pytest

from registry.testing import CONNECTIONS
from runs import execution
from runs.models import TestRun
from tests.pulls_helpers import FORKS_ON, WITH_SECOND_STRATEGY, body, listed_tests, post, switch
from tests.runs_helpers import DEPLOYED

ROOT = Path(__file__).resolve().parent.parent
PR = "/pr/jwoglom/TandemKit/9004/"


# ---------------------------------------------------------------- 3: a new strategy by config


WORKFLOW_STRATEGY = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ team = "nightscout/trio-codeowners" }]
root = "nightscout/Trio"
base_branch = "dev"
discover = "none"

[projects.demo.strategies.flow]
label = "Workflow test"
summary = "Runs a workflow."
runs_on = "A hosted runner"
typical_minutes = [5, 10]
max_per_user_per_day = 4
driver = "github_workflow"
connection = "main"
result = "osaid_review_result"
repo = "o/runner"
workflow = "test.yml"
ref = "main"
job = "test"

[projects.demo.strategies.flow.pr_inputs]
root = { pr = "{pr.url}" }

[[projects.demo.strategies.flow.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 100

[[projects.demo.strategies.flow.fields]]
input = "retries"
label = "Retries"
type = "number"
min = 0
max = 3
default = 1

[[projects.demo.strategies.flow.fields]]
input = "debug"
label = "Debug logging"
type = "bool"
"""
)


def test_3_a_workflow_strategy_by_config_alone_draws_validates_and_confirms(
    client, gateway, use_registry, django_user_model
):
    use_registry(WORKFLOW_STRATEGY)
    client.force_login(django_user_model.objects.create(username="someone"))
    root = "/pr/nightscout/Trio/9001/"
    tab = body(client.get(root + "testing/"))
    assert "Demo · Workflow test" in tab and "A hosted runner" in tab
    assert listed_tests(tab) == [("demo/flow", True, False)]  # no autofill set up
    html = body(client.get(root + "testing/new/?project=demo&strategy=flow"))
    assert "Demo · Workflow test" in html and "A hosted runner" in html
    assert '<textarea name="f_notes"' in html and 'maxlength="100"' in html
    assert 'type="number" name="f_retries"' in html and 'min="0"' in html and 'max="3"' in html
    assert 'type="checkbox" name="f_debug"' in html
    data = {"project": "demo", "strategy": "flow"}
    # a number out of range goes back to the form with the message
    response = client.post(root + "test/", {**data, "f_retries": "9"})
    assert "Ensure this value is less than or equal to 3." in body(response)
    assert not TestRun.objects.exists()
    # a good one reaches the confirm step, which says where it runs and what was chosen
    response = client.post(root + "test/", {**data, "f_notes": "go", "f_debug": "on"})
    html = body(response)
    assert "Demo · Workflow test" in html and "A hosted runner" in html
    assert "Retries: 1" in html and "Debug logging: Yes" in html and "go</div>" in html
    # the dispatch itself (mocked GitHub) is finished at integration, in test_driver_github_workflow
    assert not TestRun.objects.exists()


# ------------------------------------------------------- 4: two strategies on one pull request


TWO_STRATEGIES = (
    FORKS_ON
    + """
[projects.trio.strategies.quick]
label = "Quick check"
summary = "A short one."
runs_on = "Nearby"
typical_minutes = [2, 3]
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
"""
)


def test_4_two_strategies_on_one_pull_request(local_client, use_registry):
    use_registry(TWO_STRATEGIES)
    root = "/pr/nightscout/Trio/9001/"
    html = body(local_client.get(root + "testing/?project=trio"))
    assert listed_tests(html) == [("trio/simulator", True, True), ("trio/quick", True, False)]
    for strategy in ("simulator", "quick"):
        form = body(local_client.get(f"{root}testing/new/?project=trio&strategy={strategy}"))
        assert f'id="form-s-trio-{strategy}"' in form

    def run(strategy, **values):
        return post(
            local_client,
            root + "test/start/",
            project="trio",
            strategy=strategy,
            **values,
        )

    assert run("quick").status_code == 302
    assert run("quick").status_code == 409  # that very test is already running
    assert run("simulator", f_agent_minutes="15").status_code == 302
    quick, simulator = TestRun.objects.order_by("id")
    assert (quick.strategy_key, quick.label) == ("quick", "Quick check")
    assert (simulator.strategy_key, simulator.label) == ("simulator", "Simulator test")
    assert quick.strategy_snapshot["driver"] == "fake"
    assert simulator.strategy_snapshot["driver"] == "github_workflow"

    # each strategy counts its own: one is used up, the other has room
    def form_of(strategy):
        html = body(local_client.get(f"{root}testing/new/?project=trio&strategy={strategy}"))
        return html.split(f'id="form-s-trio-{strategy}"')[1].split("</form>")[0]

    quick_form, simulator_form = form_of("quick"), form_of("simulator")
    html = body(local_client.get(root + "testing/?project=trio"))
    assert "You have 0 of 1 Quick check left today" in quick_form
    assert "You have 5 of 6 Simulator tests left today" in simulator_form
    assert re.search(r"data-runner-button[^>]* disabled>Review and start", quick_form)
    assert "disabled" not in simulator_form
    assert "slots in use" not in html  # neither runs on this computer: no limit at once
    # the table names the strategy that ran each, and the next start is refused for quick only
    table = html.split("Tests of this pull request")[1]
    assert "Trio · Quick check" in table and "Trio · Simulator test" in table
    while quick.is_active:
        execution.advance(quick)
        quick.refresh_from_db()
    response = run("quick")
    assert response.status_code == 429
    assert "You have started 1 Quick check in the last 24 hours." in body(response)


# ---------------------------------------------------------------- 5: a repository in two projects


def test_5_a_shared_repository_enforces_each_projects_access_separately(local_client, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    path = "/pr/loopandlearn/OmnipodKit/9005/"  # listed by both projects

    def attempt(project, strategy):
        return post(local_client, path + "test/", project=project, strategy=strategy).status_code

    # a Trio person: Trio's strategy yes, Loop's no
    assert attempt("trio", "simulator") == 200
    assert attempt("loop", "check") == 403
    # a Loop person: the other way round
    switch(local_client, "another-example")
    assert attempt("loop", "check") == 200
    assert attempt("trio", "simulator") == 403
    # and each one's strategy gets its own run, in its own project
    assert (
        post(local_client, path + "test/start/", project="loop", strategy="check").status_code
        == 302
    )
    run = TestRun.objects.get()
    assert (run.project_key, run.strategy_key, run.repo) == (
        "loop",
        "check",
        "loopandlearn/OmnipodKit",
    )
    assert run.role == "other"


# ---------------------------------------------------------------- 6: a second driver


def test_6_the_whole_flow_passes_with_the_second_driver(
    client, gateway, use_registry, django_user_model
):
    use_registry(DEPLOYED)
    client.force_login(django_user_model.objects.create(username="someone"))
    data = {"project": "demo", "strategy": "s", "f_note": "look closely", "f_mode": "b"}
    page = body(client.get(PR + "testing/new/?project=demo&strategy=s"))
    assert "Demo · Check" in page and 'name="f_note"' in page
    confirm = client.post(PR + "test/", data)
    assert confirm.status_code == 200 and "Mode: Beta" in body(confirm)
    response = client.post(PR + "test/start/", data)
    run = TestRun.objects.get()
    assert response["Location"] == run.path
    assert run.inputs == {"extra": "jwoglom/TandemKit#9004", "note": "look closely", "mode": "b"}
    assert run.driver_used == "fake" and run.local_mode == ""
    states = []
    while run.is_active:
        execution.advance(run)
        run.refresh_from_db()
        states.append(run.state)
    assert states[-1] == "completed" and run.conclusion == "success"
    page = body(client.get(run.path))
    assert ">Finished<" in page and "Validate inputs" in page and "look closely" in page
    # the pull request's Overview and its Agentic testing tab list it
    assert run.path in body(client.get(PR))
    assert run.path in body(client.get(PR + "testing/"))


# Files that may name the stand-in driver, and why: `runs/execution.py` is the one place that
# decides which driver executes a run, which means naming the stand-in, and the words of the
# local-only outcome field. Nothing else in the app branches on a driver.
ALLOWED_TO_NAME_A_DRIVER = {"runs/execution.py"}
DRIVER_WORDS = re.compile(r"fake|github_workflow", re.IGNORECASE)


def test_6_no_view_template_or_model_branches_on_a_drivers_key():
    hits = []
    scanned = 0
    for name in ("runs", "pulls", "templates"):
        for path in sorted((ROOT / name).rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            relative = path.relative_to(ROOT).as_posix()
            scanned += 1
            if relative in ALLOWED_TO_NAME_A_DRIVER:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if DRIVER_WORDS.search(line):
                    hits.append(f"{relative}:{number}: {line.strip()}")
    assert scanned > 30
    assert not hits, "a driver is named outside runs/execution.py:\n" + "\n".join(hits)


def test_6_the_one_allowed_file_still_exists_and_names_the_stand_in():
    assert "fake" in (ROOT / "runs/execution.py").read_text()


# ---------------------------------------------------------------- the advance_run command


def test_advance_run_moves_a_stand_in_run_and_refuses_the_rest(local_client, capsys):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    post(local_client, PR + "test/start/", project="trio", strategy="simulator")
    run = TestRun.objects.get()
    call_command("advance_run", str(run.pk))
    run.refresh_from_db()
    assert run.state == "in_progress"
    assert "Run" in capsys.readouterr().out
    TestRun.objects.filter(pk=run.pk).update(driver_used="github_workflow")
    with pytest.raises(CommandError, match="not executed by the local stand-in"):
        call_command("advance_run", str(run.pk))
    with pytest.raises(CommandError, match="No run 999"):
        call_command("advance_run", "999")
    TestRun.objects.filter(pk=run.pk).update(driver_used="fake", state="completed")
    with pytest.raises(CommandError, match="not active"):
        call_command("advance_run", str(run.pk))
