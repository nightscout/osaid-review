"""`{placeholder}` strings in the config: checked when it loads, filled in when a run starts.

These are not Django templates. Filling in is one pass of a regular expression over the
template, looking each name up in a fixed dictionary. It never uses `str.format`, and the
text it inserts is never scanned again, so a pull request title or branch that happens to
contain `{pr.url}`, `{` or `}` goes in exactly as written.
"""

import re
from collections.abc import Iterable, Mapping

PLACEHOLDER = re.compile(r"\{([^{}]*)\}")

PR_NAMES = ("pr.url", "pr.repo", "pr.number", "pr.head_sha", "pr.head_ref")
FIXED_NAMES = frozenset((*PR_NAMES, "project.key", "run.id"))
INPUT_PREFIX = "inputs."


def placeholders(template: str) -> list[str]:
    return PLACEHOLDER.findall(template)


def check(template: str, input_names: Iterable[str] | None = None) -> list[str]:
    """What is wrong with a template, one sentence each (empty when it is fine).

    `input_names` is given only where `{inputs.<name>}` is allowed, and lists the names that
    may follow it.
    """
    allowed_inputs = None if input_names is None else frozenset(input_names)
    problems = []
    for name in placeholders(template):
        if name in FIXED_NAMES:
            continue
        if allowed_inputs is not None and name.startswith(INPUT_PREFIX):
            if name[len(INPUT_PREFIX) :] not in allowed_inputs:
                problems.append(f'unknown input in placeholder "{{{name}}}"')
            continue
        problems.append(f'unknown placeholder "{{{name}}}"')
    if "{" in PLACEHOLDER.sub("", template) or "}" in PLACEHOLDER.sub("", template):
        problems.append("a brace that is not part of a placeholder")
    return problems


def render(template: str, values: Mapping[str, str]) -> str:
    """Fill the placeholders in from `values`, in one pass. A name with no value is a bug in
    the caller (the config was validated on load), so it raises KeyError."""
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], template)
