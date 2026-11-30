"""A filled-in text field is drawn tall enough to read without scrolling, within a cap."""

from runs.forms import TEXT_LINE_CHARS, TEXT_ROWS, TEXT_ROWS_MAX, text_rows


def test_short_or_empty_text_keeps_the_usual_height():
    assert text_rows("") == TEXT_ROWS
    assert text_rows("1. Open the home screen.") == TEXT_ROWS


def test_each_line_and_each_wrapped_part_of_a_long_line_gets_a_row():
    ten_lines = "\n".join(f"{n}. step" for n in range(1, 11))
    assert text_rows(ten_lines) == 11
    one_long_line = "x" * (TEXT_LINE_CHARS * 8)
    assert text_rows(one_long_line) == 9


def test_very_long_text_stops_at_the_cap():
    assert text_rows("line\n" * 200) == TEXT_ROWS_MAX
