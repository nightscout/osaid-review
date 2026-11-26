"""The sanitiser: whatever a pull request's text holds, nothing runs and nothing loads from
elsewhere."""

import html
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils.safestring import SafeString

from pulls.render.sanitize import clean_html

ASSET = "https://github.com/user-attachments/assets/1f2e3d4c-aaaa-bbbb-cccc-0123456789ab"
CAMO = "https://camo.githubusercontent.com/abc123/68747470733a2f2f"


def tags(markup: str) -> list[str]:
    return re.findall(r"<([a-z0-9]+)", markup)


def attribute(markup: str, name: str) -> str:
    found = re.search(rf'\b{name}="([^"]*)"', markup)
    assert found, f"no {name} in {markup}"
    return html.unescape(found.group(1))


def test_the_result_is_marked_safe_and_nothing_is_empty():
    assert isinstance(clean_html("<p>x</p>"), SafeString)
    assert clean_html("") == ""
    assert isinstance(clean_html(""), SafeString)


def test_ordinary_markup_survives():
    raw = (
        "<h2>Title</h2><p>Some <strong>bold</strong>, <em>italic</em> and <code>code</code>"
        "<br>next</p><blockquote><p>quote</p></blockquote><hr>"
        "<details open><summary>More</summary><p>text</p></details>"
        "<pre><code>a &lt; b &amp;&amp; c</code></pre>"
    )
    out = clean_html(raw)
    for fragment in ("<h2>Title</h2>", "<strong>bold</strong>", "<details open", "<summary>More"):
        assert fragment in out
    assert "a &lt; b &amp;&amp; c" in out


@pytest.mark.parametrize(
    "hostile",
    [
        "<script>alert(1)</script>",
        "<SCRIPT SRC=https://evil.example/x.js></SCRIPT>",
        "<img src=x onerror=alert(1)>",
        '<p onclick="alert(1)">click</p>',
        '<a href="x" onmouseover="alert(1)">hover</a>',
        '<p style="position:fixed;top:0;left:0;width:100%;height:100%">cover</p>',
        '<iframe src="https://evil.example"></iframe>',
        '<svg onload="alert(1)"><script>alert(1)</script></svg>',
        '<form action="https://evil.example"><input name="password"><button>go</button></form>',
        '<object data="https://evil.example/x.swf"></object>',
        '<embed src="https://evil.example/x.swf">',
        "<math><mtext><table><mglyph><style><!--</style>"
        '<img title="--&gt;&lt;img src=1 onerror=alert(1)&gt;">',
        '<meta http-equiv="refresh" content="0;url=https://evil.example">',
        '<link rel="stylesheet" href="https://evil.example/x.css">',
        "<style>body{display:none}</style>",
        '<base href="https://evil.example/">',
        "<!-- <script>alert(1)</script> -->",
        '<div id="x" data-a="b" role="button" tabindex="0">x</div>',
    ],
)
def test_nothing_that_runs_or_loads_survives(hostile):
    out = clean_html(hostile).lower()
    for needle in ("<script", "onerror", "onclick", "onload", "onmouseover", "style", "<iframe"):
        assert needle not in out
    for needle in ("<svg", "<form", "<object", "<embed", "<math", "<meta", "<link", "<base"):
        assert needle not in out
    for needle in ("evil.example", " id=", "data-", "tabindex", "role=", "<!--"):
        assert needle not in out


def test_the_text_of_a_dropped_script_or_style_is_not_shown():
    assert clean_html("<p>a<script>secret()</script>b<style>x{}</style></p>") == "<p>ab</p>"


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        " JaVaScRiPt:alert(1)",
        "java\nscript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
        "vbscript:msgbox(1)",
        "//evil.example/x",
        "/pulls",
        "#fragment",
    ],
)
def test_a_link_to_anything_but_http_https_or_mail_loses_its_address(href):
    out = clean_html(f'<a href="{href}">x</a>')
    assert "href" not in out
    assert ">x</a>" in out


def test_images_and_videos_with_such_addresses_are_dropped():
    for src in ("javascript:alert(1)", "data:image/png;base64,AAAA", "//evil.example/a.png"):
        assert clean_html(f'<img src="{src}">') == ""
    assert "<video" in clean_html('<video src="data:video/mp4;base64,AAAA" controls></video>')
    assert "src" not in clean_html('<video src="data:video/mp4;base64,AAAA" controls></video>')


def test_links_open_in_a_new_tab_and_say_they_are_outside_links():
    out = clean_html('<a href="https://example.org/page" title="t" class="user-mention">x</a>')
    assert attribute(out, "href") == "https://example.org/page"
    assert attribute(out, "target") == "_blank"
    assert attribute(out, "rel").split() == ["noopener", "noreferrer", "nofollow"]
    assert attribute(out, "class") == "ext"
    assert attribute(out, "title") == "t"
    assert "mailto:a@example.org" in clean_html('<a href="mailto:a@example.org">m</a>')


def test_a_link_cannot_choose_its_own_target_or_rel():
    out = clean_html('<a href="https://example.org/" target="_self" rel="opener">x</a>')
    assert attribute(out, "target") == "_blank"
    assert "opener" not in attribute(out, "rel").replace("noopener", "")


def test_an_image_that_is_not_githubs_is_dropped_whole():
    out = clean_html('<p>a<img src="https://evil.example/pixel.png" alt="tracker">b</p>')
    assert out == "<p>ab</p>"


def test_an_image_with_no_source_is_dropped():
    assert clean_html('<p><img alt="nothing"></p>') == "<p></p>"


def test_githubs_image_is_served_by_the_proxy():
    out = clean_html(f'<img src="{ASSET}" alt="a>b" width="100" onerror="x">')
    src = attribute(out, "src")
    parts = urlsplit(src)
    assert parts.path == "/media/"
    query = parse_qs(parts.query)
    assert query["u"] == [ASSET]
    assert query["s"][0]
    assert attribute(out, "alt") == "a>b"
    assert attribute(out, "width") == "100"
    assert "github.com" not in out.replace("%2F", "/").split("src=")[0]
    assert "onerror" not in out


def test_an_image_address_keeps_its_query_through_the_proxy():
    url = f"{CAMO}?a=1&b=2"
    out = clean_html(f'<img src="{url}">')
    assert parse_qs(urlsplit(attribute(out, "src")).query)["u"] == [url]


def test_githubs_video_and_poster_are_served_by_the_proxy():
    out = clean_html(
        f'<video src="{ASSET}" poster="{CAMO}" controls muted playsinline width="300" autoplay'
        ' loop onplay="x()"></video>'
    )
    assert attribute(out, "src").startswith("/media/?u=")
    assert attribute(out, "poster").startswith("/media/?u=")
    for kept in ("controls", "muted", "playsinline", 'width="300"'):
        assert kept in out
    for gone in ("autoplay", "loop", "onplay"):
        assert gone not in out


def test_a_video_poster_from_elsewhere_is_dropped():
    out = clean_html(f'<video src="{ASSET}" poster="https://evil.example/p.png"></video>')
    assert "poster" not in out
    assert "evil.example" not in out


def test_the_link_around_an_image_points_at_the_proxied_copy_too():
    out = clean_html(f'<a href="{ASSET}"><img src="{CAMO}" alt="shot"></a>')
    assert attribute(out, "href").startswith("/media/?u=")
    assert parse_qs(urlsplit(attribute(out, "href")).query)["u"] == [ASSET]
    assert out.count("/media/?u=") == 2


def test_a_link_around_text_to_a_media_host_is_left_alone():
    out = clean_html(f'<a href="{ASSET}">the attachment</a>')
    assert attribute(out, "href") == ASSET


def test_a_link_around_an_image_to_another_host_is_left_alone():
    out = clean_html(f'<a href="https://example.org/full.png"><img src="{CAMO}"></a>')
    assert attribute(out, "href") == "https://example.org/full.png"


def test_a_checkbox_is_always_disabled():
    out = clean_html('<li class="task-list-item"><input type="checkbox" checked> done</li>')
    assert 'type="checkbox"' in out
    assert "checked" in out
    assert "disabled" in out
    unchecked = clean_html('<input type="CHECKBOX" class="task-list-item-checkbox">')
    assert "disabled" in unchecked
    assert 'class="task-list-item-checkbox"' in unchecked


@pytest.mark.parametrize(
    "field",
    [
        '<input type="text" value="x">',
        '<input type="password">',
        '<input type="file">',
        '<input type="submit" value="go">',
        "<input>",
        '<INPUT TYPE="image" src="x">',
    ],
)
def test_any_other_input_is_dropped(field):
    assert clean_html(f"<p>a{field}b</p>") == "<p>ab</p>"


def test_only_allowed_classes_stay():
    raw = (
        '<div class="markdown-alert markdown-alert-warning evil position-fixed">'
        '<p class="markdown-alert-title">Warning</p></div>'
        '<div class="highlight highlight-source-swift notranslate"><pre>'
        '<span class="pl-k">let</span> <span class="pl-c1 sneaky pl-smi">x</span></pre></div>'
        '<span class="user-mention issue-link">@example-dev</span>'
    )
    out = clean_html(raw)
    assert 'class="markdown-alert markdown-alert-warning"' in out
    assert 'class="markdown-alert-title"' in out
    assert 'class="highlight highlight-source-swift"' in out
    assert '<span class="pl-k">let</span>' in out
    assert '<span class="pl-c1 pl-smi">x</span>' in out
    assert 'class="user-mention issue-link"' in out
    for gone in ("evil", "position-fixed", "notranslate", "sneaky"):
        assert gone not in out


def test_a_class_that_only_looks_like_an_allowed_one_is_dropped():
    out = clean_html('<span class="pl-k;x highlight-source-" id="x">a</span>')
    assert out == "<span>a</span>"


def test_nested_lists_and_tables_survive():
    raw = (
        '<ul class="contains-task-list"><li class="task-list-item">'
        '<input type="checkbox" class="task-list-item-checkbox"> one<ul><li>two<ol start="3">'
        "<li>three</li></ol></li></ul></li></ul>"
        '<table><thead><tr><th align="left" colspan="2">H</th></tr></thead><tbody><tr>'
        '<td rowspan="2" align="right">a</td><td>b</td></tr></tbody><tfoot><tr><td>f</td></tr>'
        "</tfoot></table>"
        "<dl><dt>t</dt><dd>d</dd></dl><p>x<sub>2</sub><sup>3</sup><kbd>K</kbd><del>d</del></p>"
    )
    out = clean_html(raw)
    assert tags(out).count("ul") == 2
    assert 'start="3"' in out
    for fragment in ('align="left"', 'colspan="2"', 'rowspan="2"', "<tfoot>", "<dd>d</dd>"):
        assert fragment in out
    assert "<sub>2</sub>" in out


def test_a_broken_document_comes_out_well_formed():
    out = clean_html("<p>one<p>two<b>bold<i>both</b>tail</i><div>")
    assert out.count("<p>") == out.count("</p>") == 2
    assert out.count("<b>") == out.count("</b>")


def test_a_long_run_of_unclosed_inputs_costs_little():
    import time

    started = time.monotonic()
    clean_html("<input " * 20_000)
    assert time.monotonic() - started < 1


def test_nh3_escapes_what_the_post_processing_relies_on():
    """The regular expressions run on nh3's output assume an attribute value never holds a
    raw <, > or ": a change of nh3 that broke this would let them match inside a value."""
    out = str(clean_html('<p><a href="https://example.org/?q=<img src=x>&quot;">x</a></p>'))
    assert "<img" not in out
    value = out.split('href="', 1)[1].split('"', 1)[0]
    assert "<" not in value and ">" not in value
