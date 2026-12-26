"""The form every comment of the bot about a run has: one line that says who triggered it and what
came of it, and the details folded under it.

The marker holds the run's `run_uuid`, which ties the comment to its row (runs.TestRun or
reviews.AgenticReview). The headline is HTML, and the details are GitHub's Markdown: an agent's
words, which must not end the fold early or swallow what follows it (`contained`).
"""

import html
import re

from github import commenter

MARK = "<!-- osaid-review-status-update-comment:{} -->"
BODY_MAX = 60_000

LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_FOLD_TAG = re.compile(r"<(/?)(details|summary)\b", re.IGNORECASE)
_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_FENCE = re.compile(r"( {0,3})(`{3,}|~{3,})(.*)")


def mention(login: str) -> str:
    """The person who triggered it: the one mention a comment makes."""
    if LOGIN.fullmatch(login):
        return f"@{login}"
    return html.escape(commenter.quiet(login))


def _open_fence(text: str) -> str:
    """The line that closes a code block the text leaves open, or ""."""
    indent = fence = ""
    for line in text.splitlines():
        found = _FENCE.fullmatch(line)
        if not fence:
            # a backtick after the opening ones makes it code in a line, not a block
            if found and not (found[2][0] == "`" and "`" in found[3]):
                indent, fence = found[1], found[2]
        elif (found and found[2].startswith(fence) and not found[3].strip()) or (
            line.strip() and len(line) - len(line.lstrip(" ")) < len(indent)
        ):
            fence = ""
    return indent + fence if fence else ""


def _without_comments(text: str) -> str:
    kept = []
    while "<!--" in text:
        before, _, rest = text.partition("<!--")
        inside, closed, after = rest.partition("-->")
        if not closed:
            kept += [before, "<\u200b!--", inside.replace("<!--", "<\u200b!--")]
            text = ""
            break
        kept.append(before)
        text = after
    return "".join([*kept, text])


def contained(text: str) -> str:
    """The text, unable to reach past the fold it is put in: no HTML comments (nor a marker of its
    own), no fold it opens and leaves open or closes without having opened, no open code block."""
    text = _without_comments(text).strip()
    depth, balanced = 0, True
    for slash, tag in _FOLD_TAG.findall(_CODE.sub("", text)):
        if tag.lower() == "details":
            depth += -1 if slash else 1
            balanced = balanced and depth >= 0
    if depth or not balanced:
        text = _FOLD_TAG.sub("<\u200b\\1\\2", text)
    fence = _open_fence(text)
    return f"{text}\n{fence}" if fence else text


def comment(run_uuid: str, headline: str, details: str, closing: str) -> str:
    """`headline` is HTML, `details` an agent's Markdown, and `closing` Markdown of our own that is
    kept whole when the details have to be cut."""

    def laid_out(inside: str) -> str:
        return (
            f"{MARK.format(run_uuid)}\n\n"
            f"<details><summary>\n🤖 {headline}\n\n</summary>\n<p>\n\n"
            f"{inside}\n\n</p>\n</details>\n"
        )

    if len(details) <= BODY_MAX:
        text = laid_out("\n\n".join(part for part in (contained(details), closing) if part))
        if len(text) <= BODY_MAX:
            return text
    end = f"\n\n_The comment is cut here._\n\n{closing}"
    # what `contained` may add to the details: a fence, and a character for each tag
    room = BODY_MAX - len(laid_out(end)) - 100
    cut = details[:room]
    while len(contained(cut)) > room + 100:
        cut = cut[: len(cut) - 1000]
    return laid_out(contained(cut) + end)
