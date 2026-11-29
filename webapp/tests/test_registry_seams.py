import pytest

import adapters
import drivers
from github.fixtures import Identity
from registry.testing import CONNECTIONS
from tests.conftest import make_gateway

SCOPED = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ team = "o/t" }, { permission = "maintain" }]
root = "o/demo"
base_branch = "main"
discover = "gitmodules"
extra_repos = ["o/a", "o/b"]

[projects.demo.strategies.one]
label = "One"
summary = "First."
runs_on = "Here"
typical_minutes = [2, 4]
max_active = 1
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
only_repos = ["o/a", "o/b"]
only_roles = ["other"]

[projects.demo.strategies.two]
label = "Two"
summary = "Second."
runs_on = "There"
typical_minutes = [2, 4]
max_active = 1
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
only_roles = ["root"]
"""
)


def test_the_shipped_drivers_and_adapters_are_registered():
    assert drivers.driver_keys() == ["command", "fake", "github_workflow", "local_process"]
    assert adapters.adapter_keys() == ["osaid_review_result", "trio_harness"]
    github = drivers.get_driver("github_workflow")
    assert github.capabilities == {"steps", "cancel"}
    assert github.needs_connection
    assert github.config_keys == {
        "repo": True,
        "workflow": False,
        "workflow_input": False,
        "workflows": False,
        "inputs": False,
        "rename": False,
        "ref": True,
        "job": True,
        "match_run_name": False,
    }
    assert (github.label, github.executes, github.runs_here) == ("GitHub Actions", True, False)
    fake = drivers.get_driver("fake")
    assert fake.capabilities == {"steps", "cancel"}
    assert not fake.needs_connection
    assert fake.config_keys == {}
    local = drivers.get_driver("local_process")
    assert (local.label, local.executes, local.runs_here) == ("This computer", True, True)
    assert local.capabilities == {"steps", "cancel"} and not local.needs_connection
    command = drivers.get_driver("command")
    assert (command.label, command.executes, command.runs_here) == ("Command to copy", False, False)
    assert command.capabilities == set() and not command.needs_connection
    for key in adapters.adapter_keys():
        assert adapters.get_adapter(key).provides == {
            "verdict",
            "summary",
            "report",
            "comment",
            "tested",
        }


def test_registering_twice_or_with_an_unknown_capability_is_refused():
    class Odd:
        key = "odd"
        capabilities = frozenset({"teleport"})
        provides = frozenset({"magic"})

    with pytest.raises(ValueError, match="already registered"):
        drivers.register_driver(drivers.get_driver("fake"))
    with pytest.raises(ValueError, match="unknown capability"):
        drivers.register_driver(Odd())
    with pytest.raises(ValueError, match="unknown output"):
        adapters.register_adapter(Odd())


def test_the_page_words_rules_scopes_and_forks(local_client, use_registry, use_gateway):
    use_registry(SCOPED)
    # Signing in needs one rule passed
    use_gateway(make_gateway(**{"example-dev": Identity(permissions={"o/demo": "maintain"})}))
    html = local_client.get("/strategies/").content.decode()
    assert (
        'Members of the team <span class="mono">o/t</span> or People with maintain access to '
        '<span class="mono">o/demo</span>'
    ) in html
    assert (
        'plus <span class="mono"><span title="o/a">a</span></span>, '
        '<span class="mono"><span title="o/b">b</span></span>'
    ) in html
    assert (
        'Only <span title="o/a">a</span>, <span title="o/b">b</span>, '
        "and only the repositories other than the main one"
    ) in html
    assert 'Only the main repository, <span title="o/demo">demo</span>' in html
    assert "A fork of any of these counts as Demo." in html
