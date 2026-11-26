"""The file tree, the anchors, and which files count as tests."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError

from github.gateway import FileChange
from pulls.render.tree import build_tree, file_anchor, is_test_path, status_icon
from registry.loader import load_text
from registry.model import DEFAULT_TEST_PATHS, MAX_TEST_PATHS
from registry.testing import CONNECTIONS


def change(path, status="modified", previous_path=""):
    return FileChange(path, previous_path, status, 1, 0, "@@ -1 +1 @@\n+x\n")


def shape(nodes):
    """Nested (name, children) pairs; a file is just its name."""
    return [(n.name, shape(n.children)) if n.is_dir else n.name for n in nodes]


def test_folders_nest_and_come_before_files_each_in_alphabetical_order():
    files = [
        change("README.md"),
        change("src/zeta.py"),
        change("src/Alpha.py"),
        change("src/beta.py"),
        change("docs/guide.md"),
        change("Docs2/a.md"),
        change("src/util/helpers.py"),
        change("src/util/core/deep.py"),
        change("setup.py"),
    ]
    assert shape(build_tree(files)) == [
        ("docs", ["guide.md"]),
        ("Docs2", ["a.md"]),
        (
            "src",
            [("util", [("core", ["deep.py"]), "helpers.py"]), "Alpha.py", "beta.py", "zeta.py"],
        ),
        "README.md",
        "setup.py",
    ]


def test_a_chain_of_single_child_folders_is_joined():
    tree = build_tree([change("a/b/c/one.py"), change("a/b/c/two.py"), change("x/y/z.py")])
    assert shape(tree) == [("a/b/c", ["one.py", "two.py"]), ("x/y", ["z.py"])]
    assert [n.path for n in tree] == ["a/b/c", "x/y"]
    assert tree[0].children[0].path == "a/b/c/one.py"


def test_a_folder_with_a_file_of_its_own_is_not_joined_with_its_child():
    tree = build_tree([change("a/top.py"), change("a/b/c/deep.py")])
    assert shape(tree) == [("a", [("b/c", ["deep.py"]), "top.py"])]
    assert tree[0].children[0].path == "a/b/c"


def test_a_folder_holding_two_folders_is_not_joined():
    tree = build_tree([change("a/b/x.py"), change("a/c/y.py")])
    assert shape(tree) == [("a", [("b", ["x.py"]), ("c", ["y.py"])])]


def test_file_nodes_carry_the_change_anchor_and_icon():
    changes = [
        change("a/new.py", "added"),
        change("a/old.py", "removed"),
        change("a/moved.py", "renamed", previous_path="a/was.py"),
        change("a/copy.py", "copied"),
        change("a/edit.py", "modified"),
        change("a/odd.py", "changed"),
    ]
    (folder,) = build_tree(changes)
    by_name = {n.name: n for n in folder.children}
    assert by_name["new.py"].icon == "added"
    assert by_name["old.py"].icon == "removed"
    assert by_name["moved.py"].icon == "renamed"
    assert by_name["copy.py"].icon == "added"
    assert by_name["edit.py"].icon == "modified"
    assert by_name["odd.py"].icon == "modified"
    node = by_name["moved.py"]
    assert node.file is changes[2]
    assert node.anchor == file_anchor("a/moved.py")
    assert node.path == "a/moved.py"
    assert not node.is_dir
    assert folder.is_dir and folder.file is None and folder.anchor == ""
    assert folder.file_count == 6
    assert status_icon("unchanged") == "modified"


def test_a_removed_file_and_a_new_folder_of_the_same_name_can_both_show():
    tree = build_tree([change("lib", "removed"), change("lib/mod.py", "added")])
    assert shape(tree) == [("lib", ["mod.py"]), "lib"]


def test_an_empty_list_is_an_empty_tree_and_odd_paths_do_not_raise():
    assert build_tree([]) == []
    assert shape(build_tree([change("a//b.py"), change("/c.py")])) == [("a", ["b.py"]), "c.py"]


def test_anchors_are_stable_distinct_and_safe_as_ids():
    assert file_anchor("src/a.py") == file_anchor("src/a.py")
    assert file_anchor("src/a.py") != file_anchor("src/b.py")
    assert len(file_anchor("x")) == 14
    assert file_anchor("weird name <&>\"'/ü.py").replace("f-", "").isalnum()
    # Fixed values: a link someone shared must keep working after an upgrade
    assert file_anchor("README.md") == "f-8ec9a00bfd09"  # sha1 of the path, first 12 hex digits


# ---------------------------------------------------------------- test files


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_a.py",
        "test/a.c",
        "app/tests/helper.py",
        "src/test/java/A.java",
        "web/__tests__/a.js",
        "__tests__/a.js",
        "TandemKitTests/LastContactRowTests.swift",
        "Sources/FooTests/Bar.swift",
        "Foo/BarTests.swift",
        "Foo/BarTest.swift",
        "FooTests.swift",
        "test_models.py",
        "pkg/test_models.py",
        "pkg/models_test.py",
        "pkg/models_test.go",
        "web/app.spec.ts",
        "web/app.test.js",
        "web/app.test.tsx",
        "web/app.spec.jsx",
    ],
)
def test_the_default_patterns_find_tests(path):
    assert is_test_path(path, DEFAULT_TEST_PATHS), path


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "README.md",
        "Foo/Bar.swift",
        "contest/a.py",
        "latest/a.py",
        "attest_x.py",
        "pkg/attest_x.py",
        "pkg/models_testing.py",
        "web/app.js",
        "web/spec.ts",
        "docs/tests.md",
        "TestsHelper/a.swift",
        "Foo/BarTestz.swift",
    ],
)
def test_the_default_patterns_leave_other_files_alone(path):
    assert not is_test_path(path, DEFAULT_TEST_PATHS), path


def test_patterns_match_the_whole_path_and_star_crosses_folders():
    assert is_test_path("a/b/c/spec_helper.rb", ["*spec_helper.rb"])
    assert is_test_path("spec/a/b.rb", ["spec/*"])
    assert not is_test_path("lib/spec/a.rb", ["spec/*"])
    assert not is_test_path("Spec/a.rb", ["spec/*"])  # case matters
    assert not is_test_path("anything", [])


PROJECT = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = []
root = "example-org/demo"
base_branch = "main"
discover = "none"
extra_repos = ["example-org/extra"]
{extra}
[projects.other]
name = "Other"
access = []
root = "example-org/other"
base_branch = "main"
discover = "none"
extra_repos = ["example-org/extra"]
{other}
"""
)


def registry(extra="", other=""):
    return load_text(PROJECT.format(extra=extra, other=other), "test.toml")


def test_a_project_without_the_key_uses_the_defaults():
    reg = registry()
    assert reg.project("demo").test_paths == ()
    assert reg.test_patterns_for_repo("example-org/demo") == DEFAULT_TEST_PATHS
    assert reg.test_patterns_for_repo("example-org/stranger") == DEFAULT_TEST_PATHS
    assert reg.test_patterns_for_projects([]) == DEFAULT_TEST_PATHS


def test_a_projects_own_patterns_replace_the_defaults():
    reg = registry(extra='test_paths = ["spec/*", "*_spec.rb"]')
    assert reg.project("demo").test_paths == ("spec/*", "*_spec.rb")
    assert reg.test_patterns_for_repo("example-org/demo") == ("spec/*", "*_spec.rb")
    assert reg.test_patterns_for_repo("example-org/other") == DEFAULT_TEST_PATHS


def test_a_repository_in_several_projects_gets_the_union():
    reg = registry(extra='test_paths = ["spec/*", "e2e/*"]', other='test_paths = ["e2e/*", "qa/*"]')
    assert reg.test_patterns_for_repo("example-org/extra") == ("spec/*", "e2e/*", "qa/*")
    assert reg.test_patterns_for_projects(["other", "demo"]) == ("e2e/*", "qa/*", "spec/*")
    # One project naming none contributes the built-in list
    reg = registry(extra='test_paths = ["spec/*"]')
    assert reg.test_patterns_for_repo("example-org/extra") == ("spec/*", *DEFAULT_TEST_PATHS)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ('"spec/*"', "projects.demo.test_paths: must be a list"),
        ("[1]", "projects.demo.test_paths[0]: must be a non-empty string"),
        ('[""]', "projects.demo.test_paths[0]: must be a non-empty string"),
        ('["  "]', "projects.demo.test_paths[0]: must be a non-empty string"),
        ('["a", ["b"]]', "projects.demo.test_paths[1]: must be a non-empty string"),
        ("[" + ", ".join(f'"p{i}/*"' for i in range(MAX_TEST_PATHS + 1)) + "]", "at most 50"),
        ('["' + "x" * 201 + '"]', "at most 200 characters"),
    ],
)
def test_the_loader_rejects_bad_values(value, message):
    with pytest.raises(ImproperlyConfigured) as raised:
        registry(extra=f"test_paths = {value}")
    assert message in str(raised.value)


def test_check_config_rejects_bad_values_and_accepts_good_ones(tmp_path, capsys):
    bad = tmp_path / "bad.toml"
    bad.write_text(PROJECT.format(extra='test_paths = ["ok/*", ""]', other=""))
    with pytest.raises(CommandError) as raised:
        call_command("check_config", str(bad))
    assert "projects.demo.test_paths[1]: must be a non-empty string" in str(raised.value)
    good = tmp_path / "good.toml"
    good.write_text(PROJECT.format(extra='test_paths = ["ok/*"]', other=""))
    call_command("check_config", str(good))
    assert "OK: 2 projects" in capsys.readouterr().out
