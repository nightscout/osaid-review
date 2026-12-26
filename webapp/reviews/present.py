"""The review page's view of a saved record: what the template shows, worked out here so the
template only lays it out.

- `headline`: the findings as a sentence ("1 important finding and 1 nit").
- `tiers`: the kit's three tiers, low to high, each marked reached or not, for the tier gauge.
- `findings`: important first, then nits, then pre-existing; each with its file split into folder
  and name, and a link to that file on the Files tab.
- `checks`: each check's name split into what it checks and the tool ("Secrets", "trufflehog"),
  with a state for its colour and glyph.
- `file_groups`: the files reviewed, by tier (highest first), then by folder. A reason that every
  file of a tier shares is said once for the tier.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any

from pulls.render.tree import file_anchor

TIERS = ("low", "medium", "high")
LABEL_ORDER = {"important": 0, "nit": 1, "pre-existing": 2}
# a check's result (or the CI entry's) as the app's state names: ok, bad, run, idle
STATES = {
    "pass": "ok",
    "passed": "ok",
    "fail": "bad",
    "failed": "bad",
    "pending": "run",
    "not run": "idle",
    "none": "idle",
    "unknown": "idle",
}
_NAMED = re.compile(r"^\s*(?P<what>[^()]+?)\s*\((?P<tool>[^()]+)\)\s*$")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def headline(important: int, nits: int, pre_existing: int) -> str:
    parts = []
    if important:
        parts.append(_plural(important, "important finding", "important findings"))
    if nits:
        parts.append(_plural(nits, "nit", "nits"))
    if pre_existing:
        parts.append(_plural(pre_existing, "pre-existing issue", "pre-existing issues"))
    if not parts:
        return "No findings"
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def tiers(reached: str) -> list[dict[str, Any]]:
    top = TIERS.index(reached) if reached in TIERS else -1
    return [
        {"name": name, "reached": index <= top, "current": index == top}
        for index, name in enumerate(TIERS)
    ]


def _split(path: str) -> tuple[str, str]:
    folder, _, name = path.rpartition("/")
    return (folder + "/" if folder else ""), name


def findings(found: list[dict], pr_path: str) -> list[dict[str, Any]]:
    shown = []
    for item in sorted(found, key=lambda f: LABEL_ORDER.get(str(f.get("label")), 3)):
        path = str(item.get("file") or "")
        folder, name = _split(path)
        shown.append(
            {
                "label": str(item.get("label") or ""),
                "summary": str(item.get("summary") or ""),
                "scenario": str(item.get("failure_scenario") or ""),
                "path": path,
                "folder": folder,
                "name": name,
                "line": item.get("line") or "",
                "href": f"{pr_path}files/#{file_anchor(path)}" if path and pr_path else "",
            }
        )
    return shown


def checks(entries: list[dict]) -> list[dict[str, Any]]:
    shown = []
    for entry in entries:
        name = str(entry.get("name") or "")
        named = _NAMED.match(name)
        result = str(entry.get("result") or "")
        shown.append(
            {
                "what": (named["what"] if named else name)[:1].upper()
                + (named["what"] if named else name)[1:],
                "tool": named["tool"] if named else "",
                "result": result,
                "state": STATES.get(result.lower(), "idle"),
                "detail": str(entry.get("detail") or ""),
                "found": [f for f in entry.get("found") or () if isinstance(f, dict)],
                "ci": [c for c in entry.get("ci") or () if isinstance(c, dict)],
            }
        )
    return shown


def detail_for_anyone(check: dict[str, Any]) -> str:
    """A check's detail (of a record's, or as `checks` shows it), for people outside the app: why a
    tool broke or did not run is about this server."""
    if check.get("result") == "not run":
        return ""
    failed = STATES.get(str(check.get("result") or "").lower()) == "bad"
    if failed and not check.get("found") and not check.get("ci"):
        return "it did not pass, and named nothing"
    return str(check.get("detail") or "")


def file_groups(files: list[dict]) -> list[dict[str, Any]]:
    by_tier: dict[str, list[dict]] = {}
    for entry in files:
        by_tier.setdefault(str(entry.get("tier") or "low"), []).append(entry)
    groups = []
    for tier in sorted(by_tier, key=lambda t: -TIERS.index(t) if t in TIERS else 1):
        entries = by_tier[tier]
        reasons = {str(e.get("tier_reason") or "") for e in entries}
        shared = reasons.pop() if len(reasons) == 1 else ""
        folders: OrderedDict[str, list[dict]] = OrderedDict()
        for entry in sorted(entries, key=lambda e: str(e.get("path") or "")):
            folder, name = _split(str(entry.get("path") or ""))
            folders.setdefault(folder, []).append(
                {
                    "name": name,
                    "path": entry.get("path"),
                    "reason": "" if shared else str(entry.get("tier_reason") or ""),
                }
            )
        groups.append(
            {
                "tier": tier,
                "count": len(entries),
                "reason": shared,
                "folders": [{"folder": f, "files": items} for f, items in folders.items()],
            }
        )
    return groups


def page(review, pr_path: str) -> dict[str, Any]:
    """Everything the template shows of a review that has a record."""
    record = review.record or {}
    return {
        "headline": headline(review.important, review.nits, review.pre_existing),
        "tiers": tiers(str(record.get("tier") or "")),
        "findings": findings(review.findings, pr_path),
        "checks": checks([c for c in record.get("checks") or () if isinstance(c, dict)]),
        "file_groups": file_groups([f for f in record.get("files") or () if isinstance(f, dict)]),
        "file_count": len(record.get("files") or ()),
    }
