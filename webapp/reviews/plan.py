"""What an agentic review of a pull request's head will do, worked out before it runs, for the
Agentic review tab: the same steps as reviews.runner, from what the page already has (the changed
files, the head's CI checks) and this server's tools and model. Nothing here downloads the code or
runs anything.

- `files`: the changed files tiered by the project's preset (the runner uses the repository's own
  .review/tiers.toml instead when the head has one the pull request leaves alone; the page says
  so, since it cannot see that without the code).
- `checks`: each static check, and whether this server can run it: the tool is installed (and for
  Trivy its database is there), and for lint, a linter for each language among the changed files.
  Then the tests entry: the pull request's own CI at this commit, read and never run.
- `model`: which model reviews it, or the offline stand-in, or none (agentic review is off).
"""

from __future__ import annotations

from typing import Any

from autofill import backends as model_backends
from registry import get_registry

from . import comment, kit, present, runner, tools

READY, NOT_HERE, NOTHING = "ok", "warn", "idle"  # the review page's check states (rv-<state>)


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _preset_name(project_key: str) -> str:
    try:
        return get_registry().project(project_key).review.preset
    except KeyError:
        return "default"


def files(changed: list, project_key: str) -> dict[str, Any]:
    """The changed files by tier, as the runner tiers them (by the preset)."""
    config = kit.preset(_preset_name(project_key))
    tiered = runner.tier_files(changed, config)
    counted = {tier: sum(1 for t in tiered if t["tier"] == tier) for tier in kit.TIERS}
    exempt = [t["path"] for t in tiered if not t["tier"]]
    kept = [t for t in tiered if t["tier"]]
    parts = [f"{counted[tier]} {tier}" for tier in reversed(kit.TIERS) if counted[tier]]
    if exempt:
        parts.append(f"{len(exempt)} exempt")
    return {
        "count": len(tiered),
        # "2 high, 1 low and 1 exempt"
        "split": ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts),
        "preset": config.get("_preset", "default"),
        "top": kit.highest([t["tier"] for t in tiered]),
        "counts": [
            {"tier": tier, "count": counted[tier]} for tier in reversed(kit.TIERS) if counted[tier]
        ],
        "exempt": exempt,
        "groups": present.file_groups(kit_files(kept)),
    }


def kit_files(tiered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"path": t["path"], "tier": t["tier"], "tier_reason": t["tier_reason"]} for t in tiered]


def _lint(changed: list) -> dict[str, Any]:
    entry = {"what": "Lint", "tool": "lintgate", "detail": ""}
    if tools.find("git") is None:
        return {
            **entry,
            "state": NOT_HERE,
            "result": "Not installed here",
            "detail": "git is not installed, which the kit's lintgate needs.",
        }
    gate = kit.lintgate_module()
    languages = sorted(
        {gate.language_of(c.path) for c in changed if c.status != "removed"} - {None}
    )
    if not languages:
        return {
            **entry,
            "state": NOTHING,
            "result": "Nothing to lint",
            "detail": "No changed file is in a language lintgate lints (Python, JavaScript "
            "and TypeScript, Kotlin, Swift).",
        }
    linters, absent = [], []
    for language in languages:
        for name, _fn, needs in gate.LANGUAGES[language][1]:
            needs = (needs,) if isinstance(needs, str) else needs
            where = f", where the repository has {' or '.join(needs)}" if needs else ""
            found = any(tools.find(alt) for alt in (name, *gate.ALTERNATIVE_NAMES.get(name, ())))
            (linters if found else absent).append(f"{name} for {language.capitalize()}{where}")
    detail = "New findings only, in the lines this change adds."
    if linters:
        detail += " Runs " + "; ".join(linters) + "."
    if absent:
        detail += " Not installed here: " + "; ".join(absent) + "."
    if linters:
        return {**entry, "state": READY, "result": "Will run", "detail": detail}
    return {**entry, "state": NOT_HERE, "result": "Not installed here", "detail": detail}


def _tool(what: str, name: str, does: str) -> dict[str, Any]:
    if tools.find(name) is None:
        return {
            "what": what,
            "tool": name,
            "state": NOT_HERE,
            "result": "Not installed here",
            "detail": f"{does} {name} is not installed on this server, so it is recorded "
            "as not run.",
        }
    return {"what": what, "tool": name, "state": READY, "result": "Will run", "detail": does}


def _trivy() -> dict[str, Any]:
    entry = _tool(
        "Vulnerabilities",
        "trivy",
        "Known vulnerabilities in the dependencies the changed files declare, from a database "
        "already on this server (nothing is downloaded during a review).",
    )
    if entry["state"] == READY and not (tools.trivy_cache() / "db" / "trivy.db").is_file():
        return {
            **entry,
            "state": NOT_HERE,
            "result": "Not installed here",
            "detail": "Trivy is installed but its vulnerability database is not, so it is "
            "recorded as not run.",
        }
    return entry


def _ci(head_checks) -> dict[str, Any]:
    entry = {"what": "Tests", "tool": "CI checks", "state": READY, "result": "Read, not run"}
    does = (
        "The review never runs the pull request's code. It records what the pull request's "
        "own CI reports at this commit, and the model is told about any failing check."
    )
    if head_checks is None:
        return {**entry, "detail": does + " GitHub's checks could not be read just now."}
    if not head_checks.items:
        return {**entry, "detail": does + " There are no checks on this commit yet."}
    parts = [
        f"{n} {word}"
        for n, word in (
            (head_checks.failed, "failed"),
            (head_checks.running, "running"),
            (head_checks.passed, "passed"),
            (head_checks.skipped, "skipped"),
        )
        if n
    ]
    return {**entry, "detail": f"{does} Now: {', '.join(parts)}."}


def checks(changed: list, head_checks, reads_code: bool) -> list[dict[str, Any]]:
    """The four static checks and the tests entry, in the order the record lists them."""
    static = [
        _lint(changed),
        _tool(
            "Secrets",
            "trufflehog",
            "Credentials and keys in the changed files, with the kit's detectors. A found "
            "secret is not checked against its service.",
        ),
        _tool(
            "Risky patterns",
            "semgrep",
            "The kit's own rules only, never the registry's or the repository's.",
        ),
        _trivy(),
    ]
    if not reads_code:
        static = [
            {
                **c,
                "state": NOT_HERE,
                "result": "Not run here",
                "detail": "This server's offline stand-in reads no code, so the static checks are "
                "recorded as not run.",
            }
            for c in static
        ]
    return [*static, _ci(head_checks)]


def model() -> dict[str, Any]:
    backend = model_backends.active()
    if not backend:
        return {"kind": "off"}
    if backend == model_backends.FAKE:
        return {"kind": "stand-in"}
    return {"kind": "model", "name": model_backends.model_for(backend)}


def build(project_key: str, changed_files, head_checks) -> dict[str, Any]:
    """Everything the tab shows of what a review would do. `changed_files` is PullData.files()
    (None when GitHub could not list them)."""
    shown: dict[str, Any] = {"model": model(), "comment": comment.allowed(project_key)}
    reads_code = shown["model"]["kind"] == "model"
    listed = list(changed_files.files) if changed_files is not None else []
    shown["complete"] = changed_files is not None and changed_files.complete
    try:
        shown["files"] = files(listed, project_key) if changed_files is not None else None
        shown["checks"] = checks(listed, head_checks, reads_code)
    except kit.KitMissing as error:
        shown["files"], shown["checks"], shown["kit_missing"] = None, [], str(error)
    return shown
