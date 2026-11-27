"""Unified diffs read into rows, with the code coloured a side at a time."""

import html
import re

from django.utils.safestring import SafeString

from pulls.render.diff import (
    ADD,
    CTX,
    DEL,
    NOTE,
    LineBudget,
    count_changes,
    lexer_for,
    parse_patch,
)

SWIFT = """@@ -10,6 +10,7 @@ struct Row {
 let a = 1
-let b = 2
+let b = 3
+let c = 4
 let d = 5
@@ -40,3 +41,3 @@ extension Row {
 func f() {}
-    return 1
+    return 2
"""


def kinds(hunk) -> list[str]:
    return [row.kind for row in hunk.rows]


def text_of(row) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", row.html))


def test_rows_carry_line_numbers_on_both_sides_across_hunks():
    first, second = parse_patch(SWIFT, "Row.swift")
    assert first.header == "@@ -10,6 +10,7 @@ struct Row {"
    assert kinds(first) == [CTX, DEL, ADD, ADD, CTX]
    assert [(r.old, r.new) for r in first.rows] == [
        (10, 10),
        (11, None),
        (None, 11),
        (None, 12),
        (12, 13),
    ]
    assert [(r.old, r.new) for r in second.rows] == [(40, 41), (41, None), (None, 42)]
    assert [text_of(r) for r in second.rows] == ["func f() {}", "    return 1", "    return 2"]


def test_a_missing_newline_note_has_no_numbers():
    patch = (
        "@@ -1,2 +1,2 @@\n a\n-b\n\\ No newline at end of file\n+c\n\\ No newline at end of file\n"
    )
    (hunk,) = parse_patch(patch, "x.txt")
    assert kinds(hunk) == [CTX, DEL, NOTE, ADD, NOTE]
    note = hunk.rows[2]
    assert (note.old, note.new) == (None, None)
    assert text_of(note) == "\\ No newline at end of file"
    # The note does not move the counters
    assert (hunk.rows[3].old, hunk.rows[3].new) == (None, 2)


def test_a_header_without_counts_and_a_blank_context_line():
    patch = "@@ -3 +3 @@\n-old\n+new\n\n tail\n"
    (hunk,) = parse_patch(patch, "x.txt")
    assert kinds(hunk) == [DEL, ADD, CTX, CTX]
    assert [(r.old, r.new) for r in hunk.rows[2:]] == [(4, 4), (5, 5)]
    assert text_of(hunk.rows[2]) == ""


def test_rows_are_safe_strings_with_pygments_classes():
    (hunk,) = parse_patch("@@ -1 +1 @@\n+let x = 1\n", "a.swift")
    code = hunk.rows[0].html
    assert isinstance(code, SafeString)
    assert re.search(r'<span class="k\w?">let</span>', code)


def test_a_multi_line_comment_is_coloured_on_every_line():
    patch = "@@ -1,0 +1,4 @@\n+/* first\n+   second\n+   third */\n+let x = 1\n"
    (hunk,) = parse_patch(patch, "a.swift")
    for row in hunk.rows[:3]:
        assert 'class="cm"' in row.html or 'class="c' in row.html, row.html
    assert "second" in hunk.rows[1].html
    assert re.search(r'<span class="c\w*">\s*second', hunk.rows[1].html)
    assert '<span class="c' not in hunk.rows[3].html


def test_the_old_side_is_highlighted_as_one_piece_too():
    # The comment opens on a deleted line and ends on a context line
    patch = "@@ -1,3 +1,2 @@\n-/* a\n-b\n  c */\n+x\n"
    (hunk,) = parse_patch(patch, "a.swift")
    assert 'class="c' in hunk.rows[0].html
    assert 'class="c' in hunk.rows[1].html


def test_angle_brackets_and_ampersands_are_escaped_in_code_and_text():
    patch = "@@ -1,2 +1,2 @@\n-if a < b && c > d {\n+if a <script>alert(1)</script> & b {\n \\<b>\n"
    (hunk,) = parse_patch(patch, "a.swift")
    for row in hunk.rows:
        assert "<script>" not in row.html
        assert "<b>" not in row.html
    assert text_of(hunk.rows[0]) == "if a < b && c > d {"
    assert text_of(hunk.rows[1]) == "if a <script>alert(1)</script> & b {"
    assert text_of(hunk.rows[2]) == "\\<b>"
    assert "&amp;&amp;" in hunk.rows[0].html


def test_unknown_file_types_are_plain_escaped_text():
    (hunk,) = parse_patch("@@ -1 +1 @@\n+a <b> & c\n", "data.unknownext")
    assert hunk.rows[0].html == "a &lt;b&gt; &amp; c"
    assert type(lexer_for("data.unknownext")).__name__ == "TextLexer"


def test_the_language_comes_from_the_name_never_the_content():
    assert type(lexer_for("script.py")).__name__ == "PythonLexer"
    assert type(lexer_for("deep/er/Dockerfile")).__name__ == "DockerLexer"
    (hunk,) = parse_patch("@@ -1 +1 @@\n+#!/usr/bin/env python\n", "run")
    assert hunk.rows[0].html == "#!/usr/bin/env python"


def test_quotes_in_code_cannot_break_out_of_the_markup():
    (hunk,) = parse_patch('@@ -1 +1 @@\n+s = "\\"><img src=x onerror=alert(1)>"\n', "a.py")
    assert "<img" not in hunk.rows[0].html
    assert "&lt;img" in hunk.rows[0].html


def test_the_budget_turns_off_colour_past_the_page_cap():
    budget = LineBudget(page_lines=4, file_lines=100)
    patch = "@@ -1,0 +1,3 @@\n+let a = 1\n+let b = 2\n+let c = 3\n"
    first = parse_patch(patch, "a.swift", budget=budget)
    second = parse_patch(patch, "b.swift", budget=budget)
    assert "<span" in first[0].rows[0].html
    assert "<span" not in second[0].rows[0].html
    assert second[0].rows[0].html == "let a = 1"
    assert budget.page_lines == 1


def test_the_budget_has_a_cap_per_file_that_each_file_gets_afresh():
    budget = LineBudget(page_lines=1000, file_lines=3)
    big = "@@ -1,0 +1,4 @@\n" + "+let a = 1\n" * 4
    small = "@@ -1,0 +1,2 @@\n" + "+let a = 1\n" * 2
    assert "<span" not in parse_patch(big, "a.swift", budget=budget)[0].rows[0].html
    assert "<span" in parse_patch(small, "b.swift", budget=budget)[0].rows[0].html


def test_without_a_budget_a_default_per_file_cap_applies():
    rows = "+let a = 1\n" * 5001
    (hunk,) = parse_patch(f"@@ -1,0 +1,5001 @@\n{rows}", "a.swift")
    assert len(hunk.rows) == 5001
    assert "<span" not in hunk.rows[0].html


def test_a_patch_that_is_not_a_diff_never_raises():
    for patch in (
        "",
        "\n",
        "garbage",
        "@@",
        "@@ -a +b @@\n+x",
        "+x\n-y\n z\n",
        "@@ -1 +1 @@\r\n+crlf\r\n",
        "@@ -1 +1 @@\n+tab\there\x0bvertical\x0cform\u2028sep\rlone\n",
        "@@ -1 +1 @@\n" + "+" + "x" * 300_000 + "\n",
        "\x00\x01",
    ):
        for row in (r for hunk in parse_patch(patch, "a.swift") for r in hunk.rows):
            assert isinstance(row.html, SafeString)


def test_lines_before_the_first_header_are_kept_as_a_hunk_but_git_headers_are_skipped():
    hunks = parse_patch("some text\n+added\n", "a.txt")
    assert [kinds(h) for h in hunks] == [[CTX, ADD]]
    assert hunks[0].header == ""
    full = "diff --git a/a b/a\nindex 1..2 100644\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+y\n"
    (hunk,) = parse_patch(full, "a.txt")
    assert kinds(hunk) == [DEL, ADD]


def test_a_lone_carriage_return_does_not_misalign_the_lines():
    (hunk,) = parse_patch("@@ -1,0 +1,3 @@\n+a\n+b\rc\n+d\n", "a.py")
    assert [text_of(r) for r in hunk.rows] == ["a", "b\rc", "d"]


def test_count_changes_comes_from_the_rows():
    hunks = parse_patch(SWIFT, "Row.swift")
    assert count_changes(hunks) == (3, 2)
    assert count_changes([]) == (0, 0)
    assert count_changes(parse_patch("", "a.txt")) == (0, 0)


# ---------------------------------------------------------------- what a crafted patch costs


def _coloured(hunks) -> bool:
    return any("<span" in str(row.html) for hunk in hunks for row in hunk.rows)


def test_a_hunk_with_a_very_long_line_is_plain():
    from pulls.render.diff import LONG_LINE

    patch = "@@ -0,0 +1,2 @@\n+int a = 1;\n+" + "a " * LONG_LINE
    assert not _coloured(parse_patch(patch, "Evil.java"))


def test_once_the_page_has_spent_its_time_the_rest_is_plain():
    from pulls.render.diff import LineBudget

    budget = LineBudget(seconds=0)
    assert not _coloured(parse_patch("@@ -0,0 +1 @@\n+int a = 1;", "A.java", budget=budget))


def test_the_page_has_a_budget_of_characters_too():
    from pulls.render.diff import LineBudget

    budget = LineBudget(page_chars=15)
    first = parse_patch("@@ -0,0 +1 @@\n+int a = 1;", "A.java", budget=budget)
    second = parse_patch("@@ -0,0 +1 @@\n+int b = 2;", "B.java", budget=budget)
    assert _coloured(first) and not _coloured(second)


def test_a_big_hunk_is_coloured_a_line_at_a_time():
    from pulls.render.diff import BLOCK_CHARS

    lines = ["int value = 1;"] * (BLOCK_CHARS // 10)
    patch = f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + line for line in lines)
    hunks = parse_patch(patch, "Big.java")
    assert _coloured(hunks)
    assert all('<span class="kt">int</span>' in str(row.html) for row in hunks[0].rows)
