"""How many tests run at once: one at a time on this computer, counted across every project and
strategy (Trio's and Loop's share one Mac), and no limit on GitHub Actions, which queues its runs
itself. The config cannot set it either way.

Offline, the stand-in executes every start, a "This computer" one too, and such a run counts as
using this computer. Nothing here reaches GitHub or runs a test for real."""

import re

import pytest
from django.core.exceptions import ImproperlyConfigured

from registry.loader import load_text
from runs import execution, limits
from runs.models import AuditEvent, TestRun
from tests.pulls_helpers import SHIPPED_CONFIG, body, listed_tests, post, switch

PR = "/pr/nightscout/Trio/9001/"  # in Trio
START = PR + "test/start/"
LOOP_PR = "/pr/LoopKit/Loop/9010/"  # in Loop
LOOP_START = LOOP_PR + "test/start/"
TRIO = {"project": "trio", "strategy": "simulator"}
LOOP = {"project": "loop", "strategy": "simulator"}
BUSY = "Busy: a test is already running on this computer."


@pytest.fixture
def here(settings):
    """Runs on this computer offered, as in local mode (they are off in tests otherwise)."""
    settings.LOCAL_RUNS = True


def form_of(html: str, entry: str) -> str:
    return html.split(f'id="form-s-{entry}"')[1].split("</form>")[0]


def test_a_test_on_this_computer_blocks_another_projects_test_there(local_client, here):
    assert post(local_client, START, **TRIO, runner="local").status_code == 302
    first = TestRun.objects.get()
    # offline the stand-in ran it in this computer's place, and it still counts as using it
    assert first.driver_used == execution.STAND_IN_KEY
    assert first.strategy_snapshot["driver"] == "local_process"
    assert limits.on_this_computer() == (first,)

    switch(local_client, "another-example")  # may start Loop's tests, not Trio's
    for path in (LOOP_PR + "test/", LOOP_START):  # the confirm step refuses, and the start
        response = post(local_client, path, **LOOP, runner="local")
        assert response.status_code == 429
        html = body(response)
        assert BUSY in html and f'href="{first.path}"' in html
    assert TestRun.objects.count() == 1
    refused = AuditEvent.objects.get(action="start_refused")  # the start, not the confirm step
    assert refused.detail == BUSY and refused.project_key == "loop"

    # GitHub Actions is somebody else's machines: Loop's test still starts there
    assert post(local_client, LOOP_START, **LOOP, runner="actions").status_code == 302
    assert TestRun.objects.count() == 2


def test_a_test_on_this_computer_blocks_another_strategys_test_there(
    local_client, here, use_registry
):
    use_registry(
        SHIPPED_CONFIG.read_text()
        + """
[projects.trio.strategies.quick]
label = "Quick check"
summary = "A short one, on this computer."
runs_on = "This computer"
typical_minutes = [2, 3]
max_per_user_per_day = 5
driver = "local_process"
directory = "~/somewhere"
command = ["./go"]
result = "osaid_review_result"
"""
    )
    assert post(local_client, START, project="trio", strategy="quick").status_code == 302
    response = post(local_client, START, **TRIO, runner="local")
    assert response.status_code == 429 and BUSY in body(response)
    assert TestRun.objects.count() == 1


def test_the_form_says_whether_this_computer_is_free_and_links_to_the_test_using_it(
    local_client, here
):
    url = LOOP_PR + "testing/new/?project=loop&strategy=simulator&runner=local"
    switch(local_client, "another-example")
    loop = form_of(body(local_client.get(url)), "loop-simulator")
    assert "This computer is free" in loop and "Busy:" not in loop
    assert not re.search(r'data-blocked="[^"]*local', loop)

    switch(local_client, "example-dev")
    post(local_client, START, **TRIO, runner="local")
    run = TestRun.objects.get()

    switch(local_client, "another-example")
    loop = form_of(body(local_client.get(url)), "loop-simulator")
    assert "This computer is free" not in loop
    # beside where it runs, in the runner's own details
    info = loop.split('<div class="runner-info" data-for-runner="local"')[1].split("</fieldset>")[0]
    banner = info.split('<div class="banner warn" role="status">')[1].split("</div>")[0]
    assert f"<p>{BUSY}</p>" in banner
    link = re.search(rf'<a href="{run.path}">(.*?)</a>', banner)
    assert link and link.group(1).startswith("Trio · Simulator test on ")
    assert "#9001" in link.group(1) and "started by example-dev" in banner
    assert 'data-blocked="local" disabled>Review and start</button>' in loop
    # GitHub Actions says nothing about how many run at once, and is not blocked
    assert "slots in use" not in loop

    # once it has finished, this computer is free again
    while run.is_active:
        execution.advance(run)
        run.refresh_from_db()
    loop = form_of(body(local_client.get(url)), "loop-simulator")
    assert "This computer is free" in loop and BUSY not in loop


def test_the_picker_says_it_for_a_strategy_run_only_on_this_computer(
    local_client, here, use_registry
):
    use_registry(
        SHIPPED_CONFIG.read_text()
        + """
[projects.trio.strategies.quick]
label = "Quick check"
summary = "A short one, on this computer."
runs_on = "Your Mac"
typical_minutes = [2, 3]
max_per_user_per_day = 5
driver = "local_process"
directory = "~/somewhere"
command = ["./go"]
result = "osaid_review_result"
"""
    )
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert "Your Mac · usually 2 to 3 minutes · This computer is free" in html
    post(local_client, START, **TRIO, runner="local")
    html = body(local_client.get(PR + "testing/?project=trio"))
    assert "Your Mac · usually 2 to 3 minutes · Busy: a test is already running on this" in html
    assert listed_tests(html)[0] == ("trio/simulator", True, True)  # the tab says; the form stops


def test_an_older_runs_max_active_is_not_read(local_client):
    """Runs started while max_active was a setting keep it in their snapshot: it is ignored."""
    assert post(local_client, START, **TRIO, f_agent_minutes="15").status_code == 302
    run = TestRun.objects.get()
    assert "max_active" not in run.strategy_snapshot
    TestRun.objects.filter(pk=run.pk).update(
        strategy_snapshot={**run.strategy_snapshot, "max_active": 1}
    )
    assert local_client.get(run.path).status_code == 200
    assert post(local_client, START, **TRIO, f_agent_minutes="45").status_code == 302


@pytest.mark.parametrize(
    ("runner", "reason"),
    [
        ("actions", "GitHub Actions queues its runs itself, so the app does not limit how many"),
        ("local", "this computer runs one test at a time, counted across every project and"),
    ],
)
def test_the_config_refuses_max_active_on_github_actions_and_this_computer(runner, reason):
    table = f"[projects.trio.strategies.simulator.runners.{runner}]\n"
    text = SHIPPED_CONFIG.read_text()
    load_text(text)
    assert text.count(table) == 1
    with pytest.raises(ImproperlyConfigured) as raised:
        load_text(text.replace(table, table + "max_active = 2\n"))
    where = f"projects.trio.strategies.simulator.runners.{runner}.max_active"
    assert f"{where}: not a setting: {reason}" in str(raised.value)
