from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from registry import get_registry
from registry.loader import load_path, load_text
from registry.testing import CONNECTIONS

ROOT = Path(__file__).resolve().parent.parent

ACCESS = (
    'access = [{ team = "example-org/demo-team" }, '
    '{ permission = "triage", repo = "example-org/other" }]'
)

BASE = (
    CONNECTIONS
    + """
[connections.other-app]

[projects.demo]
name = "Demo"
access = [{ team = "example-org/demo-team" }, { permission = "triage", repo = "example-org/other" }]
root = "example-org/demo"
base_branch = "main"
discover = "none"
extra_repos = ["example-org/extra"]

[projects.demo.strategies.quick]
label = "Quick test"
summary = "Does a thing."
runs_on = "Somewhere"
typical_minutes = [1, 5]
max_per_user = 3
driver = "fake"
result = "osaid_review_result"

[projects.demo.strategies.quick.pr_inputs]
root = { target = "{pr.url}" }
other = { extra = "{pr.repo}#{pr.number}" }

[projects.demo.strategies.quick.fixed_inputs]
mode = "{project.key}"

[[projects.demo.strategies.quick.fields]]
input = "pump"
label = "Pump"
type = "choice"
default = "a"
choices = [{ value = "a", label = "A" }, { value = "b", label = "B", only_roles = ["other"] }]

[[projects.demo.strategies.quick.fields]]
input = "setup"
label = "Setup"
type = "choice"
show_if = { pump = ["b"] }
choices = [{ value = "x", label = "X" }]

[[projects.demo.strategies.quick.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 100

[[projects.demo.strategies.quick.fields]]
input = "count"
label = "Count"
type = "number"
min = 1
max = 5
default = 2

[[projects.demo.strategies.quick.fields]]
input = "flag"
label = "Flag"
type = "bool"
default = false

[[projects.demo.strategies.quick.fields]]
input = "branch"
label = "Branch"
type = "branch"
default = "feature/x-1"
"""
)


def bad(*swaps: tuple[str, str], text: str = BASE) -> str:
    """The problems reported for BASE with each (old, new) swap made."""
    for old, new in swaps:
        assert old in text, old
        text = text.replace(old, new, 1)
    with pytest.raises(ImproperlyConfigured) as raised:
        load_text(text, "config/projects.toml")
    return str(raised.value)


def test_a_valid_config_loads_into_immutable_objects():
    registry = load_text(BASE)
    demo = registry.project("demo")
    assert [c.name for c in registry.connections] == ["main", "other-app"]
    assert registry.default_connection.name == "main"
    assert registry.project_keys == ("demo",)
    assert [r.kind for r in demo.access] == ["team", "permission"]
    assert demo.access[1].repo == "example-org/other"
    strategy = demo.strategy("quick")
    assert [f.input for f in strategy.fields] == [
        "pump",
        "setup",
        "notes",
        "count",
        "flag",
        "branch",
    ]
    assert strategy.field("setup").show_if == {"pump": ("b",)}
    with pytest.raises(AttributeError):
        demo.name = "Changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        strategy.fixed_inputs["mode"] = "x"  # type: ignore[index]


def test_a_permission_rule_defaults_to_the_projects_root():
    registry = load_text(BASE.replace('{ team = "example-org/demo-team" }, ', ""))
    assert registry.project("demo").access[0].repo == "example-org/other"
    registry = load_text(BASE.replace('repo = "example-org/other" ', "").replace(", }", " }"))
    assert registry.project("demo").access[1].repo == "example-org/demo"


def test_an_empty_access_list_is_valid():
    text = BASE.replace(
        ACCESS,
        "access = []",
    )
    assert load_text(text).project("demo").access == ()


def test_roles_and_membership_ignore_case():
    demo = load_text(BASE).project("demo")
    assert demo.role_of("Example-Org/DEMO") == "root"
    assert demo.role_of("example-org/Extra") == "other"
    assert demo.role_of("example-org/found-later") is None
    assert (
        demo.role_of("example-org/found-later", discovered=["Example-Org/Found-Later"]) == "other"
    )
    registry = load_text(BASE)
    assert registry.projects_for_repo("EXAMPLE-ORG/extra") == (demo,)
    assert registry.projects_for_repo("someone/else") == ()


def test_strategy_and_choice_scoping():
    strategy = load_text(BASE).project("demo").strategy("quick")
    assert strategy.applies_to("a/b", "root")
    pump = strategy.field("pump")
    assert [c.value for c in pump.visible_choices("example-org/demo", "root")] == ["a"]
    assert [c.value for c in pump.visible_choices("example-org/extra", "other")] == ["a", "b"]

    scoped = (
        load_text(
            BASE.replace(
                'driver = "fake"',
                'driver = "fake"\nonly_repos = ["Example-Org/Extra"]\nonly_roles = ["other"]',
            )
        )
        .project("demo")
        .strategy("quick")
    )
    assert scoped.applies_to("example-org/extra", "other")
    assert not scoped.applies_to("example-org/extra", "root")
    assert not scoped.applies_to("example-org/demo", "other")


def test_the_shipped_config_and_the_documented_example_are_valid():
    shipped = load_path(ROOT / "config" / "projects.toml")
    assert shipped.project_keys == (
        "trio",
        "loop",
        "nocturne",
        "rockit",
        "unifiedaid",
        "simulators",
    )
    assert load_path(ROOT / "config" / "projects.example.toml").projects


def test_the_registry_is_loaded_when_the_app_starts_and_cached():
    assert get_registry() is get_registry()
    assert get_registry().project_keys == (
        "trio",
        "loop",
        "nocturne",
        "rockit",
        "unifiedaid",
        "simulators",
    )


def test_the_registry_can_be_swapped_and_comes_back(use_registry):
    before = get_registry()
    use_registry(BASE)
    assert get_registry().project_keys == ("demo",)
    use_registry(ROOT / "config" / "projects.example.toml")
    assert get_registry().project_keys != ("demo",)
    # (the fixture restores `before` after the test)
    assert before.project_keys == ("trio", "loop", "nocturne", "rockit", "unifiedaid", "simulators")


# ---------------------------------------------------------------- rejections


def test_an_unknown_key_is_refused_at_every_level():
    for old, new, where in (
        (
            "[connections.other-app]\n",
            "[connections.other-app]\ncolour = 1\n",
            "connections.other-app",
        ),
        ('name = "Demo"', 'name = "Demo"\nlogo = 1', "projects.demo"),
        (
            '{ team = "example-org/demo-team" }',
            '{ team = "example-org/demo-team", x = 1 }',
            "access[0]",
        ),
        ('driver = "fake"', 'driver = "fake"\nspeed = 3', "projects.demo.strategies.quick"),
        ('label = "Pump"', 'label = "Pump"\ncolour = 3', "fields[0]"),
        ('{ value = "a", label = "A" }', '{ value = "a", label = "A", icon = 1 }', "choices[0]"),
    ):
        message = bad((old, new))
        assert "config/projects.toml: " in message and where in message, where
        assert "unknown key" in message


def test_an_unknown_top_level_table_is_refused():
    assert 'unknown table "servers"' in bad(
        ("[connections.other-app]", "[servers.x]\n[connections.other-app]")
    )


def test_the_message_names_the_file_and_the_place():
    message = bad(("show_if = { pump", "show_if = { pumpp"))
    assert (
        "config/projects.toml: projects.demo.strategies.quick.fields[1].show_if: "
        'unknown field "pumpp" (did you mean "pump"?)'
    ) in message


def test_an_unknown_driver_or_adapter_is_refused():
    assert 'projects.demo.strategies.quick.driver: unknown driver "faek"' in bad(
        ('driver = "fake"', 'driver = "faek"')
    )
    assert 'quick.result: unknown adapter "osaid_result"' in bad(
        ('result = "osaid_review_result"', 'result = "osaid_result"')
    )


def test_a_key_the_driver_does_not_know_is_refused_and_one_it_needs_is_required():
    github = (
        'driver = "fake"',
        'driver = "github_workflow"\nconnection = "main"\nrepo = "o/r"\nworkflow = "w.yml"\n'
        'ref = "main"\njob = "j"',
    )
    assert load_text(BASE.replace(*github))
    assert 'unknown key "workflo"' in bad(github, ('workflow = "w.yml"', 'workflo = "w.yml"'))
    assert 'missing "job" (needed by the "github_workflow" driver)' in bad(
        github, ('\njob = "j"', "")
    )
    assert 'missing "connection" (needed by the "github_workflow" driver)' in bad(
        github, ('\nconnection = "main"', "")
    )


def test_the_driver_checks_its_own_settings():
    github = (
        'driver = "fake"',
        'driver = "github_workflow"\nconnection = "main"\nrepo = "o/r"\nworkflow = "w.yml"\n'
        'ref = "main"\njob = "j"\nmatch_run_name = "run {inputs.pump} {inputs.target}"',
    )
    assert load_text(BASE.replace(*github))
    assert 'unknown input in placeholder "{inputs.nope}"' in bad(
        github, ("{inputs.pump}", "{inputs.nope}")
    )
    assert 'unknown placeholder "{pr.title}"' in bad(github, ("{inputs.pump}", "{pr.title}"))
    assert '"repo" must look like owner/name' in bad(github, ('repo = "o/r"', 'repo = "nope"'))


def test_a_missing_connection_is_refused():
    assert 'quick.connection: unknown connection "mian" (did you mean "main"?)' in bad(
        ('driver = "fake"', 'driver = "fake"\nconnection = "mian"')
    )


def test_exactly_one_connection_must_be_the_default():
    assert "exactly one connection" in bad(("default = true", "default = false"))
    assert "found 2" in bad(("[connections.other-app]", "[connections.other-app]\ndefault = true"))


def test_connection_names_are_checked():
    assert "the name must be lowercase" in bad(
        ("[connections.other-app]", "[connections.Other_App]")
    )


def test_show_if_must_name_a_declared_field_and_a_valid_value():
    assert 'unknown field "pumpp"' in bad(("show_if = { pump", "show_if = { pumpp"))
    assert 'fields[1].show_if.pump: "z" is not one of the choices of "pump"' in bad(
        ('show_if = { pump = ["b"] }', 'show_if = { pump = ["z"] }')
    )
    assert "cannot depend on itself" in bad(("show_if = { pump", "show_if = { setup"))
    # A later field may be named: the order does not matter
    assert load_text(
        BASE.replace('label = "Pump"\n', 'label = "Pump"\nshow_if = { flag = true }\n')
    )


def test_duplicate_field_inputs_are_refused():
    assert 'fields[2].input: duplicate field input "pump"' in bad(
        ('input = "notes"', 'input = "pump"')
    )


def test_a_field_cannot_share_an_input_with_one_the_strategy_sets():
    # fixed_inputs: every pull request
    assert 'fields[2].input: "mode" is also set by pr_inputs or fixed_inputs' in bad(
        ('input = "notes"', 'input = "mode"')
    )
    # pr_inputs: when the roles overlap...
    assert '"target" is also set by pr_inputs' in bad(('input = "notes"', 'input = "target"'))
    # ...and not when the field is for a role the pull request input is not set for
    only_other = BASE.replace('input = "notes"\n', 'input = "target"\nonly_roles = ["other"]\n')
    assert load_text(only_other)


def test_an_input_cannot_be_in_both_pr_inputs_and_fixed_inputs():
    assert 'input "target" is in both' in bad(('mode = "{project.key}"', 'target = "x"'))


def test_a_duplicate_key_is_reported_with_the_file():
    with pytest.raises(ImproperlyConfigured) as raised:
        load_text(BASE + '\n[projects.demo]\nname = "Again"\n', "config/projects.toml")
    assert str(raised.value).startswith("config/projects.toml: ")


def test_a_file_that_is_not_toml_or_not_there_is_reported_with_its_path(tmp_path):
    broken = tmp_path / "broken.toml"
    broken.write_text("this is = = not toml")
    with pytest.raises(ImproperlyConfigured, match=r"broken\.toml: "):
        load_path(broken)
    with pytest.raises(ImproperlyConfigured, match=r"missing\.toml: cannot read"):
        load_path(tmp_path / "missing.toml")


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("{pr.url}", "{pr.title}", 'unknown placeholder "{pr.title}"'),
        ("{pr.repo}#{pr.number}", "{inputs.pump}", 'unknown placeholder "{inputs.pump}"'),
        ('mode = "{project.key}"', 'mode = "{oops"', "a brace that is not part of a placeholder"),
    ],
)
def test_placeholders_outside_the_allowed_set_are_refused(old, new, expected):
    assert expected in bad((old, new))


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            'type = "text"',
            'type = "textarea"',
            "must be one of: text, choice, bool, number, branch",
        ),
        ("max_length = 100", "max_length = 0", "fields[2].max_length: must be a whole number"),
        ('type = "text"\nmax_length = 100', 'type = "text"', 'missing "max_length"'),
        (
            'type = "bool"',
            'type = "bool"\nmax_length = 3',
            '"max_length" does not apply to a field of type "bool"',
        ),
        ("min = 1\nmax = 5", "min = 9\nmax = 5", "min is larger than max"),
        ("default = 2", "default = 9", "must be a number between min and max"),
        ("default = false", 'default = "no"', "must be true or false"),
        ('default = "feature/x-1"', 'default = "has space"', "must be a branch name"),
        ('default = "feature/x-1"', 'default = "-upload-pack=x"', "must be a branch name"),
        ('default = "feature/x-1"', 'default = "a/../b"', "must be a branch name"),
        ('default = "a"', 'default = "zzz"', "must be one of the choices' values"),
        ('choices = [{ value = "x", label = "X" }]', "choices = []", "at least one choice"),
        (
            '{ value = "b", label = "B", only_roles = ["other"] }',
            '{ value = "a", label = "B" }',
            'duplicate value "a"',
        ),
        ('only_roles = ["other"]', 'only_roles = ["leaf"]', "must be one of: root, other"),
        (
            '{ value = "b", label = "B", only_roles = ["other"] }',
            '{ value = "b", label = "B", except_repos = ["not a repo"] }',
            'except_repos[0]: "not a repo" must be a repository, owner/name',
        ),
        (
            '{ value = "b", label = "B", only_roles = ["other"] }',
            '{ value = "b", label = "B", formerly = ["a"] }',
            'choices[1].formerly: "a" is already another value',
        ),
        (
            '{ value = "b", label = "B", only_roles = ["other"] }',
            '{ value = "b", label = "B", formerly = ["old", "old"] }',
            'choices[1].formerly: "old" is already another value',
        ),
        (
            "typical_minutes = [1, 5]",
            "typical_minutes = [5, 1]",
            "typical_minutes: must be [least, most]",
        ),
        (
            "max_per_user = 3",
            "max_per_user = 0",
            "max_per_user: must be a whole number, 1 or more",
        ),
        ("max_per_user = 3", "max_per_user = 1.5", "max_per_user"),
        (
            'discover = "none"',
            'discover = "submodules"',
            "discover: must be one of: gitmodules, org, none",
        ),
        ('root = "example-org/demo"', 'root = "demo"', "root: must look like"),
        ('{ team = "example-org/demo-team" }', '{ team = "x", permission = "write" }', "either"),
        (
            'permission = "triage"',
            'permission = "owner"',
            "must be one of: write, triage, maintain, admin",
        ),
        (
            "[connections.other-app]",
            "[connections.other-app]\ndefault = 1",
            "must be true or false",
        ),
    ],
)
def test_other_values_are_checked(old, new, expected):
    assert expected in bad((old, new))


def test_a_project_needs_its_basics_and_an_explicit_access_list():
    for needle in ('name = "Demo"\n', 'root = "example-org/demo"\n', 'base_branch = "main"\n'):
        key = needle.split(" ")[0]
        assert f'projects.demo: missing "{key}"' in bad((needle, ""))
    assert 'missing "access"' in bad(
        (
            ACCESS + "\n",
            "",
        )
    )


def test_all_the_errors_are_collected_together():
    message = bad(
        ('driver = "fake"', 'driver = "faek"'),
        ("show_if = { pump", "show_if = { pumpp"),
        ('input = "notes"', 'input = "pump"'),
        ('discover = "none"', 'discover = "nope"'),
        ("[connections.other-app]", "[connections.other-app]\ndefault = true"),
    )
    lines = message.splitlines()
    assert len(lines) >= 4
    assert all(line.startswith("config/projects.toml: ") for line in lines)


def test_a_choice_left_out_for_a_repository_moves_its_default_to_the_first_one_offered():
    text = BASE.replace(
        '{ value = "a", label = "A" }',
        '{ value = "a", label = "A", except_repos = ["Example-Org/Extra"] }',
    )
    pump = load_text(text).project("demo").strategy("quick").field("pump")
    assert [c.value for c in pump.visible_choices("example-org/extra", "other")] == ["b"]
    assert pump.default_for("example-org/extra", "other") == "b"  # the only one offered there
    assert [c.value for c in pump.visible_choices("example-org/demo", "root")] == ["a"]
    assert pump.default_for("example-org/demo", "root") == "a"
    assert pump.default == "a"  # what the backend assumes when nothing is sent


def test_the_comment_bot_is_never_a_strategys_connection():
    github = (
        'driver = "fake"',
        'driver = "github_workflow"\nconnection = "bot"\nrepo = "o/r"\nworkflow = "w.yml"\n'
        'ref = "main"\njob = "j"',
    )
    bot = (
        "[connections.other-app]\n",
        "[connections.other-app]\n\n[connections.bot]\ncomments = true\n",
    )
    assert "bot" in bad(github, bot)
    assert load_text(BASE.replace(*bot)).comment_connection.name == "bot"
