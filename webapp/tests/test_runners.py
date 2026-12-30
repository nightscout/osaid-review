"""A test with more than one way to run it: the runners of the config, which ones a page offers,
the command a person copies, a run on this computer, and the limits each runner keeps.

Nothing here reaches GitHub or runs a test for real: in offline mode the stand-in runs every
run, and where a start is real (live-read) a runner is only asked about, never started."""

import re
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from drivers import github_workflow
from github.fixtures import Identity
from osaid_review.localmode import LIVE_READ, OFFLINE
from registry import get_registry, templates
from registry.loader import load_text
from registry.testing import CONNECTIONS
from runs import execution
from runs.models import TestRun
from runs.views import _rerun_url
from tests.conftest import make_gateway
from tests.pulls_helpers import body, post, switch

PR = "/pr/jwoglom/TandemKit/9004/"
FORM = PR + "testing/new/?project=trio&strategy=simulator"
TEST = PR + "test/"
START = PR + "test/start/"
TRIO = {"project": "trio", "strategy": "simulator"}


def runs():
    return list(TestRun.objects.order_by("id"))


# ---------------------------------------------------------------- the config

RUNNERS = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ permission = "write" }]
root = "o/demo"
base_branch = "main"
discover = "none"

[projects.demo.strategies.s]
label = "Check"
summary = "Looks at it."
result = "osaid_review_result"

[projects.demo.strategies.s.runners.cloud]
driver = "fake"
label = "Cloud"
runs_on = "Somebody's machines"
help = "Needs nothing more."
typical_minutes = [1, 2]
max_per_user = 3
can_read_private = ["o/demo"]

[projects.demo.strategies.s.runners.paste]
driver = "command"
runs_on = "Your own computer"
command = ["./go"]
"""
)


def test_a_strategy_lists_its_runners_in_order_with_their_own_settings():
    strategy = load_text(RUNNERS).project("demo").strategy("s")
    cloud, paste = strategy.runners
    assert (cloud.key, cloud.label, cloud.driver, cloud.help) == (
        "cloud",
        "Cloud",
        "fake",
        "Needs nothing more.",
    )
    assert (cloud.typical_minutes, cloud.max_per_user) == ((1, 2), 3)
    assert cloud.reads_private("O/Demo") and not cloud.reads_private("o/other")
    # a runner that starts nothing: its driver's name, and no minutes or limits
    assert (paste.key, paste.label, paste.typical_minutes, paste.max_per_user) == (
        "paste",
        "Command to copy",
        None,
        0,
    )
    assert strategy.runner("paste") is paste


def test_a_strategy_with_one_way_to_run_may_say_it_in_its_own_table():
    text = RUNNERS.split("[projects.demo.strategies.s.runners.cloud]")[0].replace(
        'result = "osaid_review_result"',
        'result = "osaid_review_result"\ndriver = "fake"\nruns_on = "Here"\n'
        "typical_minutes = [1, 2]\nmax_per_user = 1",
    )
    (runner,) = load_text(text).project("demo").strategy("s").runners
    assert (runner.key, runner.label, runner.runs_on) == ("default", "Stand-in", "Here")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'result = "osaid_review_result"',
            'result = "osaid_review_result"\nmax_per_user = 2',
            "belongs",
        ),
        (
            'result = "osaid_review_result"',
            'result = "osaid_review_result"\nmax_active = 2',
            "max_active: not a setting: GitHub Actions queues its runs itself, and this computer",
        ),
        ('runs_on = "Your own computer"', 'runs_on = "Yours"\nmax_active = 1', "starts nothing"),
        ('runs_on = "Somebody\'s machines"\n', "", 'missing "runs_on"'),
        (
            "[projects.demo.strategies.s.runners.cloud]",
            "[projects.demo.strategies.s.runners.Cloud]",
            "lowercase",
        ),
        ('driver = "fake"', 'driver = "fakes"', 'did you mean "fake"'),
        ('label = "Cloud"', 'label = ""', "non-empty string"),
    ],
)
def test_runners_are_checked_when_the_config_loads(old, new, message):
    assert old in RUNNERS
    with pytest.raises(ImproperlyConfigured, match=message):
        load_text(RUNNERS.replace(old, new, 1))


def test_a_strategy_without_any_runner_is_refused():
    text = RUNNERS.split("[projects.demo.strategies.s.runners.cloud]")[0]
    with pytest.raises(ImproperlyConfigured, match='missing "runners"'):
        load_text(text)


def test_the_shipped_harness_strategies_run_three_ways():
    registry = get_registry()
    for key, rename in (("trio", None), ("loop", {"trio": "loop"})):
        strategy = registry.project(key).strategy("simulator")
        assert [r.key for r in strategy.runners] == ["actions", "local", "command"]
        actions, local, command = strategy.runners
        assert actions.options["workflow_input"] == "pump"
        files = {v: w["file"] for v, w in actions.options["workflows"].items()}
        assert files == {
            "simulator": f"{key}-e2e-simulator.yml",
            "faketandem": f"{key}-e2e-tandemkit.yml",
            "pod-dash": f"{key}-e2e-dash.yml",
            "pod-o5": f"{key}-e2e-o5.yml",
        }
        assert dict(actions.options.get("rename", {})) == (rename or {})
        workflows = actions.options["workflows"]
        cgm = ["cgm"] if key == "trio" else []  # Loop's workflows have no such input
        assert workflows["simulator"].get("inputs", []) == cgm
        assert workflows["faketandem"]["inputs"] == ["pump_setup", "pump_scenario", *cgm]
        assert workflows["pod-dash"]["inputs"] == ["pump_setup"]
        assert ("nightscout" in actions.options["inputs"]) is (key == "trio")
        assert (local.driver, local.max_per_user) == ("local_process", 6)
        assert local.options["command"] == ["./trio-test-harness", "job", "run"]
        assert local.options["directory_env"] == "TRIO_TEST_HARNESS_DIR"
        assert command.driver == "command"
        assert command.options["setup"][0].endswith("gh repo clone jwoglom/trio-test-harness")
        assert strategy.fixed_inputs["app"] == key


# Each name is what the run-name of the harness's <app>-e2e-tandemkit.yml makes of these inputs
@pytest.mark.parametrize(
    ("key", "inputs", "name"),
    [
        (
            "trio",
            {"trio": "https://github.com/nightscout/Trio/pull/1859"},
            "Trio TandemKit: https://github.com/nightscout/Trio/pull/1859 (preseed)",
        ),
        (
            "trio",
            {"submodules": "LoopKit/LoopKit#12"},
            "Trio TandemKit: feat/tandem + LoopKit/LoopKit#12 (preseed)",
        ),
        (
            "trio",
            {"submodules": "jwoglom/TandemKit#9004", "trio": "dev", "pump_setup": "walk"},
            "Trio TandemKit: dev + jwoglom/TandemKit#9004 (walk)",
        ),
        (
            "loop",
            {"trio": "https://github.com/LoopKit/LoopWorkspace/pull/7"},
            "Loop TandemKit: https://github.com/LoopKit/LoopWorkspace/pull/7 (preseed)",
        ),
        (
            "loop",
            {"submodules": "LoopKit/Loop#9010"},
            "Loop TandemKit: feat/tandem-next-dev + LoopKit/Loop#9010 (preseed)",
        ),
    ],
)
def test_a_tandem_pump_run_is_found_by_the_name_the_harness_gives_it(key, inputs, name):
    strategy = get_registry().project(key).strategy("simulator")
    config = strategy.runner("actions").options
    defaults = {f.input: str(f.default) for f in strategy.fields if f.default is not None}
    chosen = {**inputs, "pump": "faketandem"}
    file, sent, templates_ = github_workflow.plan(config, chosen, defaults)
    assert file == f"{key}-e2e-tandemkit.yml"
    run = SimpleNamespace(pk=1, strategy_snapshot={"input_defaults": defaults})
    values = github_workflow._placeholder_values(run, {"inputs": sent}, config.get("rename"))
    assert name in {templates.render(template, values) for template in templates_}


# ---------------------------------------------------------------- which runners are offered


def test_a_run_on_this_computer_is_offered_only_where_local_runs_are_on(local_client, settings):
    settings.LOCAL_RUNS = False
    html = body(local_client.get(FORM))
    assert 'name="runner" value="actions"' in html and 'value="command"' in html
    assert 'value="local"' not in html
    settings.LOCAL_RUNS = True
    html = body(local_client.get(FORM))
    assert re.findall(r'name="runner" value="(\w+)"', html)[:3] == ["actions", "local", "command"]
    assert "This computer&#x27;s iOS Simulator" in html or "This computer's iOS Simulator" in html


def test_what_runs_a_run_on_this_computer(local_mode, settings):
    settings.LOCAL_RUNS = True
    local_mode(OFFLINE)
    assert execution.executor_key("local_process") == execution.STAND_IN_KEY  # invented PRs
    assert execution.runs_for_real() is False
    local_mode(LIVE_READ)  # real pull requests: every runner's own driver, never the stand-in
    assert execution.executor_key("local_process") == "local_process"
    assert execution.executor_key("github_workflow") == "github_workflow"
    assert execution.runs_for_real() is True


def test_the_page_names_each_runners_button(local_client):
    html = body(local_client.get(FORM))
    assert "Review and start</button>" in html
    labels = re.search(r'data-labels="([^"]*)"', html).group(1).replace("&quot;", '"')
    assert '"actions": "Review and start"' in labels and '"command": "Show the command"' in labels


# ---------------------------------------------------------------- the command


def test_the_command_is_shown_and_nothing_is_started(local_client):
    response = post(
        local_client, TEST, **TRIO, runner="command", f_agent_instructions="look 'here'"
    )
    html = body(response)
    assert response.status_code == 200 and "Run this test yourself" in html
    command = re.search(
        r'<pre class="pre mono command-text" id="command-text">(.*?)</pre>', html, re.S
    )
    text = command.group(1).replace("&#x27;", "'").replace("&amp;", "&").replace("&quot;", '"')
    assert text.startswith("[ -d trio-test-harness ] || gh repo clone jwoglom/trio-test-harness")
    assert "cd trio-test-harness && \\\n  ./install.sh && \\\n  ./trio-test-harness job run" in text
    assert "-f 'submodules=jwoglom/TandemKit#9004' -f app=trio" in text
    assert "-f 'agent_instructions=look '\"'\"'here'\"'\"''" in text  # quoted for the shell
    assert "-f pump=faketandem" in text
    assert 'data-copy="#command-text"' in html
    assert not TestRun.objects.exists()


def test_the_start_address_does_not_start_a_command(local_client):
    response = post(local_client, START, **TRIO, runner="command")
    assert response.status_code == 400 and "starts nothing here: it gives a command" in body(
        response
    )
    assert not TestRun.objects.exists()


def test_someone_who_may_only_view_still_gets_the_command(local_client):
    switch(local_client, "another-example")  # may start Loop tests, and only view Trio's
    html = body(local_client.get(FORM))
    form = html.split('id="form-s-trio-simulator"')[1].split("</form>")[0]
    assert '<input type="hidden" name="runner" value="command">' in form
    assert "Show the command</button>" in form
    assert post(local_client, TEST, **TRIO, runner="command").status_code == 200
    assert post(local_client, START, **TRIO, runner="actions").status_code == 403
    assert post(local_client, START, **TRIO).status_code == 403  # no runner named: a start
    assert not TestRun.objects.exists()


def test_an_unknown_runner_is_refused(local_client):
    response = post(local_client, TEST, **TRIO, runner="elsewhere")
    assert response.status_code == 400 and "does not exist" in body(response)


def test_a_runner_this_server_does_not_offer_is_refused(local_client, settings):
    settings.LOCAL_RUNS = False
    response = post(local_client, START, **TRIO, runner="local")
    assert response.status_code == 400 and "not available on this server" in body(response)
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- runs and their limits


def test_a_run_on_this_computer_keeps_its_runner_and_its_own_limit(local_client, settings):
    settings.LOCAL_RUNS = True
    confirm = body(post(local_client, TEST, **TRIO, runner="local"))
    assert "<dt>Run with</dt><dd>This computer</dd>" in confirm
    assert '<input type="hidden" name="runner" value="local">' in confirm
    assert "for real" not in confirm  # offline: the stand-in runs it
    assert post(local_client, START, **TRIO, runner="local").status_code == 302
    (run,) = runs()
    assert (run.runner_key, run.driver_used) == ("local", "fake")
    assert run.strategy_snapshot["runner_label"] == "This computer"
    assert run.strategy_snapshot["driver"] == "local_process"
    assert run.strategy_snapshot["driver_config"]["output_flag"] == "--output"
    assert run.strategy_snapshot["input_defaults"]["pump"] == "simulator"
    page = body(local_client.get(run.path))
    assert "Simulator test of" in page and "<span>This computer</span>" in page
    # one at a time on this computer, whatever the other runners have going
    other = post(local_client, START, **TRIO, runner="local", f_agent_minutes="15")
    assert other.status_code == 429
    assert post(local_client, START, **TRIO, runner="actions").status_code == 302
    assert [r.runner_key for r in runs()] == ["local", "actions"]


def test_the_same_options_on_another_runner_are_not_a_duplicate(local_client, settings):
    settings.LOCAL_RUNS = True
    assert post(local_client, START, **TRIO, runner="actions").status_code == 302
    assert post(local_client, START, **TRIO, runner="actions").status_code == 409
    assert post(local_client, START, **TRIO, runner="local").status_code == 302


def test_testing_again_picks_the_same_runner(local_client, settings):
    settings.LOCAL_RUNS = True
    post(local_client, START, **TRIO, runner="local", f_agent_minutes="45")
    (run,) = runs()
    again = _rerun_url(run)
    assert "runner=local" in again
    html = body(local_client.get(again))
    form = html.split('id="form-s-trio-simulator"')[1].split("</form>")[0]
    assert re.search(r'value="local" id="[^"]*" checked', form)


def test_a_run_on_this_computer_for_real_says_so_before_it_starts(
    local_client, local_mode, settings, use_gateway
):
    """Live-read with LOCAL_RUNS: the confirm page says the test runs here, for real. Asked
    only: starting it would run the harness on this machine. The invented GitHub data stands in
    for the live one, so nothing reaches the network."""
    use_gateway(make_gateway(**{"example-dev": Identity(teams={"nightscout/trio-codeowners"})}))
    settings.LOCAL_RUNS = True
    local_mode(LIVE_READ)
    html = body(post(local_client, TEST, **TRIO, runner="local"))
    assert "This runs the test on this computer, for real." in html
    assert "This starts a real run on" not in html  # the other banner, for another machine's run
    assert 'name="outcome"' not in html  # its own driver will run it
    assert not TestRun.objects.exists()


# ---------------------------------------------------------------- the strategies page


def test_the_strategies_page_lists_each_way_to_run(local_client, settings):
    settings.LOCAL_RUNS = True
    html = body(local_client.get("/strategies/"))
    trio = html.split(">Trio</h2>")[1].split(">Loop</h2>")[0]
    names = re.findall(r'<p class="strat-runner-name">([^<]*)', trio)
    assert [n.strip() for n in names] == ["GitHub Actions", "This computer", "Command to copy"]
    limits = re.findall(r"<dt>Limits</dt><dd>([^<]*)</dd>", trio)
    # GitHub Actions: the daily limit only (GitHub queues its runs); this computer: one at a
    # time as well; the command: none, as it starts nothing
    assert limits == [
        "6 per person every 6 hours",
        "One at a time on this computer · 6 per person every 6 hours",
    ]
    assert "no limit applies" in trio
    assert "job run command" in trio
