"""Security requirement 10: no analytics, no third-party scripts, fonts or CDNs. Everything a page
loads is served by the app itself."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXTERNAL = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", re.IGNORECASE)
CSS_EXTERNAL = re.compile(
    r"""(?:url\(\s*["']?\s*(?:https?:)?//|@import\s+(?:url\()?\s*["']?\s*(?:https?:)?//)""", re.I
)
# Links people follow by clicking are fine; things the browser loads by itself are not.
LOADED_TAGS = re.compile(r"<(script|link|img|iframe|source|video|audio|embed|object)\b[^>]*>", re.I)


def test_templates_load_nothing_from_elsewhere():
    offenders = []
    for path in (ROOT / "templates").rglob("*.html"):
        for tag in LOADED_TAGS.finditer(path.read_text()):
            if EXTERNAL.search(tag.group(0)):
                offenders.append(f"{path.relative_to(ROOT)}: {tag.group(0)}")
    assert offenders == []


def test_stylesheets_load_nothing_from_elsewhere():
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "static").rglob("*.css")
        if CSS_EXTERNAL.search(path.read_text())
    ]
    assert offenders == []


def test_fonts_are_served_from_the_app_with_their_licence():
    fonts = ROOT / "static" / "fonts"
    for face in ("AtkinsonHyperlegibleNext", "AtkinsonHyperlegibleMono"):
        assert list(fonts.glob(f"{face}*.woff2")), face
        assert (fonts / f"OFL-{face}.txt").is_file(), face
