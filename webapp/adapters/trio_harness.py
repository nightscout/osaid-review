"""Reads what trio-test-harness produces. This module is the only place in the codebase that
knows that harness's file names.

What a run of its e2e workflow uploads (checked against the workflow, `harness/report.py`,
`harness/handoff.py` and one real run):

* `<app>-e2e-<github run id>`: a zip of the run directory (`run.json`, `highlights.json`,
  `agent-summary.md`, `comment.md`, `report.html`, `steps.jsonl`, `pr.md`, `screenshots/`...).
  `<app>` is the workflow's `app` input (`trio`, `loop`). `<app>-e2e-<id>-build-log` also exists
  after a failed build; it does not match.
* `report.html` and `comment.md`: each the file itself, un-zipped (so the artifact's name is the
  file's name). Preferred over the zip's copies; the zip's are the fallback.

Choices made here, from reading that code:

* The verdict and its summary are `highlights.json`'s, as the harness's own report shows them.
  It is written only when the verdict is one of VERDICTS, so anything else in the
  file means "no verdict". Its prose may use a little markdown; it is kept as the text it is.
* Without a verdict, the summary is `run.json`'s `summary` (the harness's own one-line-to-a-
  paragraph account of how the run ended) behind its `status`. `agent-summary.md` (the agent's
  full final answer, which the harness shows as "Agent findings" and not as a summary) is used
  only when `run.json` has no summary.
* `run.json` `build.git` records short commits (10 digits), so `tested` shas are abbreviated.
"""

import re

from drivers.artifacts import MAX_JSON_BYTES, MAX_REPORT_BYTES, MAX_TEXT_BYTES
from drivers.base import ArtifactSource

from .base import (
    ANY_SHA,
    MAX_SUMMARY_CHARS,
    MAX_TESTED,
    PROVIDES,
    REPO,
    VERDICTS,
    Problem,
    Result,
    Run,
    clean_gap,
    clean_text,
    decode_text,
    fetch,
    parse_json_object,
    register_adapter,
)

RUN_ARTIFACT = re.compile(r"(?P<app>[a-z0-9][a-z0-9_-]*)-e2e-(?P<id>[0-9]+)")
REPORT = "report.html"
COMMENT = "comment.md"
RUN_JSON = "run.json"
HIGHLIGHTS = "highlights.json"
AGENT_SUMMARY = "agent-summary.md"

# Where an app's own checkout comes from, by the `app` the harness records (harness/apps.py).
APP_REPOS = {"trio": "nightscout/Trio", "loop": "LoopKit/LoopWorkspace"}

_SLUG = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
_GITHUB_URL = re.compile(rf"(?:https://|ssh://git@|git@)github\.com[:/](?P<slug>{_SLUG})(?:/.*)?")
_PR_SLUG = re.compile(rf"(?P<slug>{_SLUG})#(?P<number>[0-9]+)")
_SLUG_THEN_BRANCH = re.compile(rf"(?P<slug>{_SLUG})[:@#].+")
_REMOTE_THEN_BRANCH = re.compile(r"[A-Za-z0-9_.-]+[:@].+")


def _find_run_artifact(names: list[str]) -> tuple[str, str] | None:
    """(artifact name, app) of the zipped run; the newest if the source somehow holds several."""
    found = [
        (int(m["id"]), name, m["app"]) for name in names if (m := RUN_ARTIFACT.fullmatch(name))
    ]
    if not found:
        return None
    _, name, app = max(found)
    return name, app


def _github_slug(url: object) -> str | None:
    match = _GITHUB_URL.fullmatch(url) if isinstance(url, str) else None
    slug = match["slug"].removesuffix(".git") if match else None
    return slug if slug and REPO.fullmatch(slug) else None


def _pr_slug(value: object) -> str | None:
    match = _PR_SLUG.fullmatch(value) if isinstance(value, str) else None
    return match["slug"] if match else None


def _branch_repo(spec: object, default: str | None) -> str | None:
    """The repository a branch spec names (harness/build.py `split_branch_spec`): a GitHub link
    or `<url>#branch`, `owner/repo:branch`, or a bare branch of the app's own repository. A spec
    naming a remote of the build machine's checkout (`origin:branch`) cannot be resolved."""
    if not isinstance(spec, str) or not spec:
        return None
    if "://" in spec or spec.startswith("git@"):
        return _github_slug(spec.split("#", 1)[0])
    if match := _SLUG_THEN_BRANCH.fullmatch(spec):
        return match["slug"]
    if _REMOTE_THEN_BRANCH.fullmatch(spec):
        return None
    return default


def _sha(value: object) -> str | None:
    return value.lower() if isinstance(value, str) and ANY_SHA.fullmatch(value) else None


def _tested(meta: dict, app: str, problems: list[Problem]) -> list[dict[str, str]]:
    """Which repositories and commits the run built, from `build.git` (see `harness/handoff.py`
    `plan()`): the app's checkout, then each overridden submodule. Anything that cannot be
    worked out is left out."""
    build = meta.get("build") if isinstance(meta.get("build"), dict) else {}
    git = build.get("git")
    if not isinstance(git, dict):
        return []
    app = next((v for v in (meta.get("app"), build.get("app")) if isinstance(v, str)), app)
    default = APP_REPOS.get(app)
    submodules = git.get("submodules") if isinstance(git.get("submodules"), dict) else {}
    submodule_pr = git.get("submodule_pr") if isinstance(git.get("submodule_pr"), dict) else None

    if git.get("pr") and not git.get("submodule_pr"):
        root = _pr_slug(git["pr"])  # a PR on the app itself
    elif git.get("submodule_pr"):
        root = _branch_repo(git.get("trio_branch"), default)  # `branch` there is the submodule's
    elif git.get("branch"):
        root = _branch_repo(git["branch"], default)
    else:
        root = None  # built as it was found: no way to say which repository that is

    tested: list[dict[str, str]] = []

    def add(repo: str | None, sha: str | None) -> None:
        if repo and sha and REPO.fullmatch(repo) and {"repo": repo, "sha": sha} not in tested:
            tested.append({"repo": repo, "sha": sha})

    add(root, _sha(git.get("sha")))
    overrides = git.get("submodule_overrides")
    for override in overrides if isinstance(overrides, list) else []:
        if not isinstance(override, dict) or not isinstance(override.get("name"), str):
            continue
        name = override["name"]
        repo = _pr_slug(override.get("pr")) or _github_slug(override.get("url"))
        if repo is None and submodule_pr and submodule_pr.get("submodule") == name:
            slug = submodule_pr.get("slug")
            repo = slug if isinstance(slug, str) and REPO.fullmatch(slug) else None
        add(repo, _sha(submodules.get(name)))
    if git.get("cherry_picks") or git.get("submodule_cherry_picks"):
        problems.append(
            Problem(
                "note",
                "The run applied cherry-picks: a tested commit may exist only on the test machine.",
            )
        )
    return tested[:MAX_TESTED]


def _fallback_summary(meta: dict | None, agent_summary: str) -> str:
    status = meta.get("status") if meta else None
    own = meta.get("summary") if meta else None
    text = clean_text(own) if isinstance(own, str) and own.strip() else agent_summary
    head = (
        f"Run status: {clean_text(status, 40)}."
        if isinstance(status, str) and status.strip()
        else ""
    )
    return clean_text("\n\n".join(part for part in (head, text) if part))


class TrioHarnessAdapter:
    key = "trio_harness"
    provides = frozenset(PROVIDES)

    def collect(self, source: ArtifactSource, run: Run) -> Result:
        problems: list[Problem] = []
        names = source.names()
        found = _find_run_artifact(names)
        zipped, name_app = found if found else (None, "trio")
        if zipped is None:
            problems.append(Problem("missing", "The run left no run artifact."))

        def member(artifact: str, name: str, cap: int, label: str) -> bytes | None:
            return fetch(source, artifact, name, cap, problems, label)

        def preferred(name: str, cap: int, label: str) -> bytes | None:
            """The un-zipped file, else the zip's copy."""
            before = len(problems)
            if name in names:
                data = member(name, name, cap, label)
                if data is not None or len(problems) > before:
                    return data
            return member(zipped, name, cap, label) if zipped else None

        report = preferred(REPORT, MAX_REPORT_BYTES, "The report")
        comment_bytes = preferred(COMMENT, MAX_TEXT_BYTES, "The comment")

        meta = highlights = None
        agent_summary = ""
        if zipped:
            raw = member(zipped, RUN_JSON, MAX_JSON_BYTES, RUN_JSON)
            meta = parse_json_object(raw) if raw is not None else None
            if meta is None:
                problems.append(
                    Problem(
                        "invalid" if raw is not None else "missing",
                        f"{RUN_JSON} could not be read.",
                    )
                )
            raw = member(zipped, HIGHLIGHTS, MAX_JSON_BYTES, HIGHLIGHTS)
            highlights = parse_json_object(raw) if raw is not None else None
            if raw is not None and highlights is None:
                problems.append(Problem("invalid", f"{HIGHLIGHTS} could not be read; ignored."))
            raw = member(zipped, AGENT_SUMMARY, MAX_TEXT_BYTES, AGENT_SUMMARY)
            agent_summary = decode_text(raw) if raw else ""

        verdict = None
        gap = ""
        summary = ""
        if highlights is not None:
            claimed = highlights.get("verdict")
            claimed = claimed.strip().lower() if isinstance(claimed, str) else None
            if claimed in VERDICTS:
                verdict = claimed
                gap = clean_gap(verdict, highlights.get("gap"))
                text = highlights.get("summary")
                summary = clean_text(text) if isinstance(text, str) else ""
            else:
                problems.append(Problem("invalid", f"{HIGHLIGHTS} has no valid verdict; ignored."))
        if not summary:
            summary = _fallback_summary(meta, agent_summary)

        return Result(
            verdict=verdict,
            gap=gap,
            summary=summary[:MAX_SUMMARY_CHARS],
            report=report or None,
            comment=decode_text(comment_bytes, MAX_TEXT_BYTES) if comment_bytes else None,
            tested=_tested(meta, name_app, problems) if meta else [],
            problems=tuple(problems),
        )


register_adapter(TrioHarnessAdapter())
