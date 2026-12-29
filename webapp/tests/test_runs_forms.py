"""Form generation: field type to widget, defaults, show_if on the server, validation."""

import re

import pytest

from registry.model import BRANCH_PATTERN
from runs.forms import BRANCH_HTML_PATTERN, StrategyForm, visible_inputs
from tests.runs_helpers import FORM_CONFIG, demo_strategy, make_form

pytestmark = pytest.mark.django_db


def row(form, name):
    return next(r for r in form.rows if r.field.input == name)


def html_of(form, name):
    return str(row(form, name).bound)


def test_each_field_type_becomes_its_widget():
    form = make_form()
    notes = html_of(form, "notes")
    assert notes.startswith("<textarea") and 'maxlength="20"' in notes
    mode = [str(radio.tag()) for radio in row(form, "mode").bound]
    assert all('type="radio"' in tag and 'name="f_mode"' in tag for tag in mode)
    assert 'value="a"' in mode[0] and " checked" in mode[0]  # the default
    verbose = html_of(form, "verbose")
    assert 'type="checkbox"' in verbose and "checked" not in verbose
    assert "checked" in html_of(form, "loud")  # a bool's default
    count = html_of(form, "count")
    assert 'type="number"' in count and 'min="1"' in count and 'max="5"' in count
    assert 'value="2"' in count
    branch = html_of(form, "branch")
    assert 'type="text"' in branch and f'pattern="{BRANCH_HTML_PATTERN}"' in branch
    assert 'maxlength="100"' in branch


def test_a_choice_shows_only_the_choices_visible_for_the_repository():
    values = lambda form: [r.data["value"] for r in row(form, "mode").bound]  # noqa: E731
    assert values(make_form()) == ["a", "b"]
    assert values(make_form(repo="o/other", role="other")) == ["a", "b", "c"]
    # and the server refuses a choice the page did not offer
    form = make_form({"f_mode": "c"})
    assert not form.is_valid() and "f_mode" in form.errors
    assert make_form({"f_mode": "c"}, repo="o/other", role="other").is_valid()


def test_a_value_a_choice_replaced_is_read_as_that_choice():
    text = FORM_CONFIG.replace(
        '{ value = "b", label = "Beta" }', '{ value = "b", label = "Beta", formerly = ["old"] }'
    ).replace('only_repos = ["o/other"] }', 'only_repos = ["o/other"], formerly = ["gone"] }')
    strategy = demo_strategy(text)
    form = StrategyForm(strategy, "o/demo", "root", data={"f_mode": "old", "f_needed": "yes"})
    drawn = [str(radio.tag()) for radio in row(form, "mode").bound]
    assert " checked" in drawn[1] and not any("old" in tag for tag in drawn)
    assert form.is_valid(), form.errors
    assert form.inputs()["mode"] == "b" and form.values()["mode"] == "b"
    assert ("f_mode", "b") in form.carried()
    assert {"label": "Mode", "value_label": "Beta"} in form.options()
    # a field shown by the new value is shown for the old one
    assert form.values()["detail"] == "x"
    # one whose choice this repository is not offered is refused, as the choice itself is
    assert not StrategyForm(strategy, "o/demo", "root", data={"f_mode": "gone"}).is_valid()


def test_a_choice_nothing_was_sent_for_shows_its_default():
    drawn = [str(radio.tag()) for radio in row(make_form({"f_notes": "x"}), "mode").bound]
    assert " checked" in drawn[0] and " checked" not in drawn[1]


def test_help_becomes_a_hint_and_show_if_a_data_attribute():
    form = make_form()
    assert row(form, "notes").field.help == "Say what to look at."
    assert row(form, "detail").show_if == '{"mode":["b"]}'
    assert row(form, "mode").show_if == ""


def test_a_value_equal_to_the_default_is_not_sent():
    form = make_form({"f_mode": "a", "f_count": "2", "f_loud": "true"})
    assert form.is_valid()
    assert form.inputs() == {"verbose": "false"}  # only the bool with no default is always sent
    # and the form still knows them, for the run page
    assert form.values() == {"mode": "a", "count": 2, "loud": True, "verbose": False}


def test_text_and_branch_left_blank_are_not_sent_and_the_rest_are_strings():
    form = make_form({"f_notes": "  ", "f_branch": "", "f_count": "4", "f_mode": "b"})
    assert not form.is_valid()  # "needed" is required once mode is b
    form = make_form(
        {
            "f_notes": "look here",
            "f_branch": "feature/x",
            "f_count": "4",
            "f_mode": "b",
            "f_detail": "y",
            "f_needed": "yes",
            "f_verbose": "on",
        }
    )
    assert form.is_valid(), form.errors
    assert form.inputs() == {
        "notes": "look here",
        "branch": "feature/x",
        "count": "4",
        "mode": "b",
        "detail": "y",
        "needed": "yes",
        "verbose": "true",
        "loud": "false",
    }


def test_a_bool_with_a_default_is_sent_only_when_it_differs():
    assert make_form({"f_loud": ""}).is_valid()
    form = make_form({})  # unchecked: false, the default is true
    assert form.is_valid() and form.inputs()["loud"] == "false"


def test_a_field_hidden_by_show_if_is_dropped_on_the_server():
    form = make_form({"f_mode": "a", "f_detail": "y", "f_needed": "text"})
    assert form.is_valid()
    assert "detail" not in form.inputs() and "needed" not in form.inputs()
    assert "detail" not in form.values() and "needed" not in form.values()
    assert ("f_detail", "y") not in form.carried() and ("f_needed", "text") not in form.carried()
    assert ("f_mode", "a") in form.carried()
    # nor is a complaint about a hidden field's value kept
    form = make_form({"f_mode": "a", "f_detail": "not-a-choice", "f_needed": "x" * 99})
    assert form.is_valid(), form.errors
    # shown, the same values are refused
    form = make_form({"f_mode": "b", "f_detail": "not-a-choice", "f_needed": "x" * 99})
    assert not form.is_valid() and {"f_detail", "f_needed"} <= set(form.errors)


def test_show_if_follows_the_default_of_the_field_it_names():
    # mode is not sent at all: its default (a) decides, and detail stays hidden
    form = make_form({"f_detail": "y"})
    assert form.is_valid() and "detail" not in form.inputs()


def test_a_required_field_is_required_only_while_it_is_shown():
    assert make_form({"f_mode": "a"}).is_valid()
    form = make_form({"f_mode": "b", "f_needed": ""})
    assert not form.is_valid() and form.errors["f_needed"] == ["This field is required."]


def test_text_is_limited_and_its_line_breaks_counted_as_one():
    assert not make_form({"f_notes": "x" * 21}).is_valid()
    assert make_form({"f_notes": "x" * 20}).is_valid()
    form = make_form({"f_notes": "a\r\nb\r\nc"})
    assert form.is_valid() and form.inputs()["notes"] == "a\nb\nc"
    assert make_form({"f_notes": "a\r\n" * 10}).is_valid()  # 20 characters, as typed


@pytest.mark.parametrize("count", ["0", "6", "-1", "x", "2.5", "1e2"])
def test_a_number_outside_its_bounds_or_not_a_whole_number_is_refused(count):
    assert not make_form({"f_count": count}).is_valid()


@pytest.mark.parametrize("count", ["1", "5", "3", " 4 "])
def test_a_number_inside_its_bounds_is_sent_as_a_whole_number(count):
    form = make_form({"f_count": count})
    assert form.is_valid()
    assert form.inputs()["count"] == count.strip()
    assert make_form({"f_count": "2"}).inputs().get("count") is None  # the default


@pytest.mark.parametrize(
    "branch",
    ["feature/x", "release-1.2", "a_b", ".hidden", "x" * 100, "a.b", "v1.0/rc-1"],
)
def test_a_branch_name_that_fits_the_pattern_is_accepted(branch):
    form = make_form({"f_branch": branch})
    assert form.is_valid(), form.errors
    assert form.inputs()["branch"] == branch


@pytest.mark.parametrize(
    "branch",
    ["-x", "a..b", "a b", "é", "x" * 101, "a;b", "a$(b)", "a\nb", "feature/x?", "a@{b}", "--help"],
)
def test_a_branch_name_outside_the_pattern_is_refused(branch):
    form = make_form({"f_branch": branch})
    assert not form.is_valid() and "f_branch" in form.errors


def test_the_pattern_given_to_the_browser_agrees_with_the_registrys():
    samples = ["feature/x", "a..b", "-x", ".x", "x" * 100, "x" * 101, "a b", "é", "a-b/c.d", ""]
    for sample in samples:
        assert bool(re.fullmatch(BRANCH_HTML_PATTERN, sample, re.ASCII)) == bool(
            BRANCH_PATTERN.fullmatch(sample)
        ), sample


def test_a_value_for_an_undeclared_input_is_never_read():
    form = make_form({"f_mode": "a", "f_post_comment": "true", "post_comment": "true", "ref": "x"})
    assert form.is_valid()
    sent = form.inputs()
    assert not {"post_comment", "ref", "f_post_comment"} & set(sent)
    assert all(name != "post_comment" for name, _ in form.carried())


def test_options_and_instructions_are_what_the_run_page_shows():
    form = make_form({"f_notes": "look\nhere", "f_mode": "b", "f_needed": "n", "f_count": "4"})
    assert form.is_valid(), form.errors
    assert form.instructions() == "look\nhere"
    labels = [(o["label"], o["value_label"]) for o in form.options()]
    assert labels == [
        ("Mode", "Beta"),
        ("Detail", "Extra"),
        ("Needed", "n"),  # a second text field is an option; only the first is the instructions
        ("Verbose", "No"),
        ("Loud", "No"),
        ("Count", "4"),
    ]


def test_options_include_fields_left_at_their_defaults_and_leave_out_empty_ones():
    form = make_form({})
    assert form.is_valid()
    labels = [o["label"] for o in form.options()]
    assert labels == ["Mode", "Verbose", "Loud", "Count"]  # no notes, no branch: nothing given
    assert form.instructions() == ""


def test_visible_inputs_handles_a_circle_and_a_missing_target():
    from types import SimpleNamespace as F

    a = F(input="a", show_if={"b": ("1",)})
    b = F(input="b", show_if={"a": ("1",)})
    c = F(input="c", show_if={"gone": ("1",)})
    assert visible_inputs([a, b, c], lambda f: "1") == {"a": False, "b": False, "c": False}
