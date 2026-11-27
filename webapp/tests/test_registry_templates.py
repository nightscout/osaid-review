import pytest

from registry import templates

VALUES = {
    "pr.url": "https://example.org/o/r/pull/1",
    "pr.repo": "o/r",
    "pr.number": "1",
    "pr.head_sha": "a" * 40,
    "pr.head_ref": "feature",
    "project.key": "demo",
    "run.id": "7",
}


def test_render_fills_every_placeholder():
    assert templates.render("{pr.repo}#{pr.number} ({project.key}, run {run.id})", VALUES) == (
        "o/r#1 (demo, run 7)"
    )


def test_text_that_looks_like_a_placeholder_goes_in_literally():
    # A pull request's branch (or title) is attacker-controlled: it is inserted once, as is
    hostile = {**VALUES, "pr.head_ref": "{pr.url}", "pr.repo": "{ {pr.number} } {0} {}"}
    assert templates.render("ref={pr.head_ref} repo={pr.repo}", hostile) == (
        "ref={pr.url} repo={ {pr.number} } {0} {}"
    )


def test_render_never_uses_python_format_syntax():
    values = {**VALUES, "pr.head_ref": "{pr.url.__class__}"}
    assert templates.render("{pr.head_ref}", values) == "{pr.url.__class__}"


def test_a_missing_value_is_an_error_not_a_blank():
    with pytest.raises(KeyError):
        templates.render("{pr.number}", {})


def test_check_accepts_the_allowed_set():
    for name in ("pr.url", "pr.repo", "pr.number", "pr.head_sha", "pr.head_ref"):
        assert templates.check(f"x {{{name}}}") == []
    assert templates.check("{project.key} {run.id}") == []
    assert templates.check("plain text") == []


def test_inputs_are_allowed_only_where_asked_and_only_when_declared():
    assert templates.check("{inputs.trio}") == ['unknown placeholder "{inputs.trio}"']
    assert templates.check("{inputs.trio}", ["trio"]) == []
    assert templates.check("{inputs.nope}", ["trio"]) == [
        'unknown input in placeholder "{inputs.nope}"'
    ]


@pytest.mark.parametrize(
    "template", ["{pr.title}", "{}", "{pr}", "{Pr.url}", "{pr.url.x}", "{ pr.url }"]
)
def test_check_refuses_anything_else(template):
    assert templates.check(template)


@pytest.mark.parametrize("template", ["{", "}", "a { b", "{pr.url", "{{pr.url}}"])
def test_check_refuses_stray_braces(template):
    assert any("brace" in problem for problem in templates.check(template))
