"""Cleaning GitHub's rendered markdown before a page shows it.

Descriptions, comments and reviews arrive as HTML that strangers wrote (GitHub renders the
markdown, and lets some raw HTML through). Nothing in it may run script, load from another host
or restyle the page. So `clean_html` keeps only an allowlist of tags, attributes and classes,
turns every address GitHub hosts an image or video at into one served by this app (the media
proxy), and drops every other. Links open in a new tab and say they are outside links.

Two things nh3 cannot do on its own are done on its own output, which is always normalised
(lower-case tags, double-quoted attributes): an `<img>` left without a source is removed, and a
link around an image points at the proxied copy, as GitHub's own links to the original do.
"""

import html
import re

from django.utils.safestring import SafeString, mark_safe
from nh3 import clean

from github.gateway import media_url_allowed

from .media import proxy_url

TAGS = frozenset(
    [
        "a",
        "abbr",
        "b",
        "blockquote",
        "br",
        "code",
        "dd",
        "del",
        "details",
        "div",
        "dl",
        "dt",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "input",
        "ins",
        "kbd",
        "li",
        "ol",
        "p",
        "pre",
        "q",
        "s",
        "samp",
        "span",
        "strike",
        "strong",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "tt",
        "ul",
        "var",
        "video",
    ]
)
# Tags whose text is dropped with them, rather than shown as plain text
DROPPED_WITH_CONTENT = frozenset(
    [
        "script",
        "style",
        "iframe",
        "object",
        "embed",
        "svg",
        "math",
        "noscript",
        "template",
        "textarea",
        "title",
        "applet",
        "frameset",
    ]
)
ATTRIBUTES = {
    "*": {"class"},
    "a": {"href", "title"},
    "img": {"src", "alt", "title", "width", "height"},
    "video": {"src", "poster", "controls", "width", "height", "muted", "playsinline"},
    "input": {"type", "checked", "disabled"},
    "td": {"align", "colspan", "rowspan"},
    "th": {"align", "colspan", "rowspan"},
    "ol": {"start"},
    "details": {"open"},
}
URL_SCHEMES = frozenset({"http", "https", "mailto"})
LINK_PREFIXES = ("http://", "https://", "mailto:")
LINK_REL = "noopener noreferrer nofollow"
# Set on every tag of the kind, whatever the text said. A link's own classes are replaced by
# "ext", which the stylesheet marks with an arrow.
FORCED = {
    "a": {"target": "_blank", "class": "ext"},
    "input": {"type": "checkbox", "disabled": ""},
}

CLASS_NAMES = frozenset(
    {
        "user-mention",
        "issue-link",
        "contains-task-list",
        "task-list-item",
        "task-list-item-checkbox",
        "markdown-alert",
        "markdown-alert-note",
        "markdown-alert-tip",
        "markdown-alert-important",
        "markdown-alert-warning",
        "markdown-alert-caution",
        "markdown-alert-title",
        "highlight",
    }
)
CLASS_PATTERN = re.compile(r"highlight-source-[\w+#.-]{1,40}|pl-[\w-]{1,20}", re.ASCII)

_TAG = r'<{name}\b(?:[^>"]|"[^"]*")*>'
# Bounded, so a long run of unclosed "<input" costs linear time; a longer tag is left to nh3,
# which makes every input it keeps a disabled checkbox anyway
_NOT_A_CHECKBOX = re.compile(
    r"<input\b(?![^>]{0,1000}\btype\s*=\s*[\"']?checkbox\b)[^>]{0,1000}>", re.I
)
_IMAGE = re.compile(_TAG.format(name="img"))
_LINK_AROUND_IMAGE = re.compile(rf"({_TAG.format(name='a')})(\s*<img\b)")
_HREF = re.compile(r'(\shref=")([^"]*)(")')


def _keep_classes(tag: str, value: str) -> str | None:
    kept = [
        name
        for name in value.split()
        if name in CLASS_NAMES or CLASS_PATTERN.fullmatch(name) or (tag == "a" and name == "ext")
    ]
    return " ".join(kept) or None


def _filter_attribute(tag: str, attribute: str, value: str) -> str | None:
    """nh3 asks this about every attribute it would keep; None removes it."""
    if attribute == "class":
        return _keep_classes(tag, value)
    if attribute in ("src", "poster") and tag in ("img", "video"):
        return proxy_url(value) if media_url_allowed(value) else None
    if tag == "a" and attribute == "href":
        # Only whole addresses: a relative one would point into this app, and nh3 can only
        # let those all through or deny the proxied addresses written below too
        return value if value.strip().lower().startswith(LINK_PREFIXES) else None
    if tag == "input" and attribute == "type":
        return "checkbox" if value.lower() == "checkbox" else None
    return value


def _proxy_image_link(match: re.Match[str]) -> str:
    """`<a href=media><img` becomes a link to the proxied copy (an `<a>` and its `<img>`)."""
    link, image = match.groups()

    def swap(found: re.Match[str]) -> str:
        url = html.unescape(found.group(2))
        if not media_url_allowed(url):
            return found.group(0)
        return found.group(1) + html.escape(proxy_url(url)) + found.group(3)

    return _HREF.sub(swap, link, count=1) + image


def _drop_sourceless_image(match: re.Match[str]) -> str:
    tag = match.group(0)
    return tag if ' src="' in tag else ""


def clean_html(raw: str) -> SafeString:
    """GitHub's `body_html` as markup that is safe to put in a page."""
    if not raw:
        return mark_safe("")
    cleaned = clean(
        _NOT_A_CHECKBOX.sub("", raw),
        tags=set(TAGS),
        clean_content_tags=set(DROPPED_WITH_CONTENT),
        attributes={tag: set(names) for tag, names in ATTRIBUTES.items()},
        attribute_filter=_filter_attribute,
        strip_comments=True,
        link_rel=LINK_REL,
        set_tag_attribute_values=FORCED,
        url_schemes=set(URL_SCHEMES),
        url_relative="pass_through",  # links are checked in _filter_attribute instead
    )
    cleaned = _LINK_AROUND_IMAGE.sub(_proxy_image_link, cleaned)
    cleaned = _IMAGE.sub(_drop_sourceless_image, cleaned)
    return mark_safe(cleaned)  # noqa: S308 (the output of nh3, allowlist above)
