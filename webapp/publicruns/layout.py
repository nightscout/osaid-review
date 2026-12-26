"""The form every comment of the bot about a run has: one line that says who triggered it and what
came of it, and the details folded under it.

The marker holds the run's `run_uuid`, which ties the comment to its row (runs.TestRun or
reviews.AgenticReview). The headline is HTML, and what is inside is GitHub's Markdown. An agent's
Markdown goes last, through `contained`: whatever it leaves open, nothing of ours comes after it.
"""

import html
import re

from github import commenter

MARK = "<!-- osaid-review-status-update-comment:{} -->"
BODY_MAX = 60_000  # GitHub refuses a comment over 65,536 characters
CUT = "\n\n_The comment is cut here._"

LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_FOLD_TAG = re.compile(r"<(/?)(details|summary)\b", re.IGNORECASE)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_LONE_COMMENT = re.compile(r"\s*<!--(?:(?!-->).)*-->\s*")


def mention(login: str) -> str:
    """The person who triggered it: the one mention a comment makes."""
    if LOGIN.fullmatch(login):
        return f"@{login}"
    return html.escape(commenter.quiet(login))


def defused(text: str) -> str:
    """The text with its fold tags and HTML comments shown as they are written: a zero-width space
    keeps them from being read as HTML."""
    return _FOLD_TAG.sub("<\u200b\\1\\2", text).replace("<!--", "<\u200b!--")


def contained(text: str) -> str:
    """An agent's Markdown that cannot end the fold it is in, or pass for a marker. It may have
    folds of its own where they plainly match: each tag on a line it starts, outside any code block.
    Comments on a line of their own go, and a code block left open is closed."""
    lines, fence, depth, plain = [], "", 0, True
    for line in text.strip().splitlines():
        found = _FENCE.fullmatch(line)
        if found and fence:
            if found[1].startswith(fence) and not found[2].strip():
                fence = ""
        elif found and not (found[1][0] == "`" and "`" in found[2]):
            fence = found[1]
            plain = plain and line[0] != " "  # it may be a list's
        elif "```" in line or "~~~" in line:
            plain = False  # one in a list or a quote, whose end is not so plain
        elif not fence and _LONE_COMMENT.fullmatch(line):
            continue
        for tag in _FOLD_TAG.finditer(line):
            if tag[2].lower() == "details":
                depth += -1 if tag[1] else 1
            plain = plain and not fence and depth >= 0 and bool(_FOLD_TAG.match(line))
        lines.append(line)
    if fence:
        lines.append(fence)
    text = "\n".join(lines)
    return text.replace("<!--", "<\u200b!--") if plain and not depth else defused(text)


def fold(run_uuid: str, headline: str, inside: str) -> str:
    return (
        f"{MARK.format(run_uuid)}\n\n"
        f"<details><summary>\n🤖 {headline}\n\n</summary>\n<p>\n\n{inside}\n\n</p>\n</details>\n"
    )


def with_agents_text(run_uuid: str, headline: str, ours: str, text: str) -> str:
    """`ours` first, then the agent's Markdown, cut where the comment would be too long."""
    room = BODY_MAX - len(fold(run_uuid, headline, f"{ours}\n\n{CUT}"))
    cut, end = text[:room], ""
    while len(inside := contained(cut)) > room:
        cut = cut[: len(cut) - 1000]
    if len(cut) < len(text):
        end = CUT
    return fold(run_uuid, headline, f"{ours}\n\n{inside}{end}")
