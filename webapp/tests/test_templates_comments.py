"""Django's `{# ... #}` comment is single-line only: one that runs over two lines is printed on
the page as text. Every template keeps each such comment on one line (use `{% comment %}` for a
longer one)."""

from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


def test_no_template_comment_spans_two_lines():
    files = sorted(TEMPLATES.rglob("*.html"))
    assert files, "no templates found"
    offenders = []
    for path in files:
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            start = line.find("{#")
            while start != -1:
                end = line.find("#}", start + 2)
                if end == -1:
                    where = path.relative_to(TEMPLATES.parent)
                    offenders.append(f"{where}:{number}: {line.strip()}")
                    break
                start = line.find("{#", end + 2)
    assert offenders == [], "a {# comment must close with #} on the same line:\n" + "\n".join(
        offenders
    )
