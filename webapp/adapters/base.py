"""What a result adapter is, and the table of the adapters that exist.

An adapter turns what a finished run left behind into the one normalized result every
strategy shares. Strategies name an adapter by key.
"""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from drivers.base import ArtifactSource, ArtifactTooLarge

PROVIDES = frozenset({"verdict", "summary", "report", "comment", "tested"})
# partial: what was tested worked, but something that matters could not be checked
VERDICTS = ("works", "partial", "broken", "inconclusive")

PROBLEM_KINDS = ("missing", "too_large", "invalid", "note")
MAX_SUMMARY_CHARS = 10_000
MAX_GAP_CHARS = 100
MAX_TESTED = 20

Run = Any

# owner/name as GitHub spells them; "." and ".." are not names
REPO = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*/(?!\.{1,2}$)[A-Za-z0-9_.-]+")
FULL_SHA = re.compile(r"[0-9a-fA-F]{40}")
ANY_SHA = re.compile(r"[0-9a-fA-F]{7,40}")
# One file of an artifact, by name: no directories, no "..", nothing that is not a plain name.
MEMBER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_BIDI_CONTROLS = {*range(0x202A, 0x202F), *range(0x2066, 0x206A)}


@dataclass(frozen=True)
class Problem:
    """Something the adapter could not read or refused to trust, in words for the run page.

    `kind`: "missing" (not there), "too_large" (there, but over a size limit) or "invalid"
    (there, but malformed or untrustworthy; the offending part was left out) or "note" (worth
    knowing, nothing was lost).
    """

    kind: str
    message: str


@dataclass(frozen=True)
class Result:
    """What a run found, normalized. Every text is plain text from an untrusted source: show it
    escaped and preformatted. `tested` shas are 40 hex digits from the generic contract, and may
    be abbreviated (7 or more) when a tool only recorded a short one: compare with `sha_matches`.
    """

    verdict: str | None = None  # one of VERDICTS, or None for no verdict
    summary: str = ""
    report: bytes | None = None  # HTML, untrusted
    comment: str | None = None
    tested: list[Mapping[str, str]] = field(default_factory=list)  # {"repo": ..., "sha": ...}
    problems: tuple[Problem, ...] = ()
    gap: str = ""  # with "partial": the biggest thing not checked, in a few words


def sha_matches(left: str | None, right: str | None) -> bool:
    """Whether two commit ids name the same commit, either being possibly abbreviated."""
    if not left or not right or not ANY_SHA.fullmatch(left) or not ANY_SHA.fullmatch(right):
        return False
    left, right = left.lower(), right.lower()
    return left.startswith(right) or right.startswith(left)


def clean_text(value: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    """Untrusted text made safe to keep: control and direction-override characters out (newlines
    and tabs stay), trimmed, and cut at `limit` characters."""
    kept = [
        ch
        for ch in value.replace("\r\n", "\n").replace("\r", "\n")
        if ch in "\n\t" or (unicodedata.category(ch) != "Cc" and ord(ch) not in _BIDI_CONTROLS)
    ]
    text = "".join(kept).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def clean_gap(verdict: str | None, value: object) -> str:
    """The gap of a "partial" verdict as one short line, to follow "Partly verified: "."""
    if verdict != "partial" or not isinstance(value, str):
        return ""
    line = " ".join(re.sub(r"[`*]", "", clean_text(value)).split())
    return clean_text(line.rstrip(" ."), MAX_GAP_CHARS)


def decode_text(data: bytes, limit: int = MAX_SUMMARY_CHARS) -> str:
    return clean_text(data.decode("utf-8", errors="replace"), limit)


def parse_json_object(data: bytes) -> dict | None:
    """A JSON object from untrusted bytes, or None for anything else (including bad nesting)."""
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def fetch(
    source: ArtifactSource,
    artifact: str,
    member: str,
    max_bytes: int,
    problems: list[Problem],
    what: str | None = None,
) -> bytes | None:
    """`source.read` where a file that is too large returns None and adds a "too_large" problem,
    and one that is absent returns None. Absence is the caller's to report, since whether it
    matters depends on the file. Any other error is the source failing (network, storage), not
    bad input: it propagates, so the caller can try again later instead of keeping half a result."""
    try:
        return source.read(artifact, member, max_bytes)
    except ArtifactTooLarge:
        problems.append(Problem("too_large", f"{what or member} is too large to read."))
    return None


class ResultAdapter(Protocol):
    key: str
    provides: frozenset[str]  # a subset of PROVIDES

    def collect(self, source: ArtifactSource, run: Run) -> Result: ...


_ADAPTERS: dict[str, ResultAdapter] = {}


def register_adapter(adapter: ResultAdapter, *, replace: bool = False) -> ResultAdapter:
    if not adapter.key or not set(adapter.provides) <= PROVIDES:
        raise ValueError(f"Adapter {adapter.key!r} has an empty key or an unknown output.")
    if adapter.key in _ADAPTERS and not replace:
        raise ValueError(f"An adapter is already registered for {adapter.key!r}.")
    _ADAPTERS[adapter.key] = adapter
    return adapter


def get_adapter(key: str) -> ResultAdapter:
    return _ADAPTERS[key]


def adapter_keys() -> list[str]:
    return sorted(_ADAPTERS)
