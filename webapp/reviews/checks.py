"""The kit's static checks, run on a pull request's changed files where the tools are installed on
this server. A tool that is not installed is "not run", with the reason; one that fails to run is
"fail"; nothing is ever a pass by default (the kit's REVIEW.md: no fail-open path).

The code under review is the pull request author's, so nothing here executes it, and no check
reads configuration from it that could make a tool run something:

- lint (new findings): the kit's lintgate, in a throwaway git repository of two commits made here
  from the changed files: the head's content, and before it the base's, rebuilt by reversing
  GitHub's patch of each file (a file GitHub sent no patch for is left out). It runs only the
  linters it would run in the repository (ruff; biome, detekt and swiftlint only where the
  repository configures them; ktlint where it is set up); each reads its configuration as data
  and none runs project code. A language whose linter is not installed is named as not run. The
  repository's git has no hooks or filters: it is made here, with git's system and global
  configuration switched off.
- semgrep (kit rules): only the kit's rules (templates/.semgrep), on the changed files, with
  metrics and version checks off; never the registry or the repository's own config.
- secrets (trufflehog): the changed files, with the kit's detectors, `--no-verification` (verifying
  a found secret would send it to its service) and `--no-update`.
- vulnerabilities (trivy): filesystem mode with the kit's trivy.yaml, an empty ignore file (never
  the repository's .trivyignore or trivy.yaml), offline (`--skip-db-update --offline-scan`) and
  only with a database already in REVIEW_TRIVY_CACHE_DIR; results only for changed files.

The tools are found by reviews.tools: in REVIEW_TOOLS_DIR (deploy/tools/install.py's pinned
versions, swiftlint among them on Linux), else on PATH.

Each tool gets REVIEW_TOOL_SECONDS, an environment of PATH (REVIEW_TOOLS_DIR's bin/ ahead of the
server's), HOME (in the work folder) and the locale only, and no tokens.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from django.conf import settings

from github.gateway import FileChange

from . import kit, tools

PASS, FAIL, NOT_RUN = "pass", "fail", "not run"
FOUND_MAX = 50
DETAIL_MAX = 200
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _check(name: str, result: str, detail: str, found: Iterable[dict] = ()) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "result": result,
        "detail": detail[:DETAIL_MAX].replace("|", "/"),
    }
    listed = list(found)[:FOUND_MAX]
    if listed:
        entry["found"] = listed
    return entry


def tool_env(work: Path) -> dict[str, str]:
    home = work / "tool-home"
    home.mkdir(parents=True, exist_ok=True)
    env = {name: os.environ[name] for name in ("LANG", "LC_ALL") if name in os.environ}
    env.update(
        {
            # the tools folder first: lintgate finds swiftlint there by name
            "PATH": tools.search_path(os.environ.get("PATH", "")),
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "SEMGREP_SEND_METRICS": "off",
            "SEMGREP_ENABLE_VERSION_CHECK": "0",
        }
    )
    return env


def _run(command: list[str], work: Path, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Raises subprocess.TimeoutExpired past REVIEW_TOOL_SECONDS."""
    # The program is found on PATH; every argument is ours, the kit's or a path in the work folder
    return subprocess.run(  # noqa: S603
        command,
        cwd=cwd or work,
        env=tool_env(work),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=settings.REVIEW_TOOL_SECONDS,
    )


def _live(code: Path, files: list[FileChange]) -> list[str]:
    """Changed files still there at the head (not removed, not a link out of the folder)."""
    found = []
    for change in files:
        if change.status == "removed":
            continue
        path = code / change.path
        if path.is_file() and not path.is_symlink():
            found.append(change.path)
    return found


def _last_line(process: subprocess.CompletedProcess) -> str:
    lines = (process.stdout + process.stderr).strip().splitlines()
    return lines[-1] if lines else ""


# ---------------------------------------------------------------- base content, from the patch


def reverse_patch(new: str, patch: str) -> str | None:
    """The file before the change, from the file after it and GitHub's hunks. None when the hunks
    do not fit the file."""
    new_lines = new.splitlines(keepends=True)
    out: list[str] = []
    at = 0  # next line of new_lines not yet copied
    lines = patch.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        header = _HUNK.match(lines[i])
        if header is None:
            i += 1
            continue
        start = int(header.group(3))
        count = int(header.group(4)) if header.group(4) is not None else 1
        begin = start - 1 if count else start
        if begin < at or begin > len(new_lines):
            return None
        out.extend(new_lines[at:begin])
        at = begin
        i += 1
        old_part: list[str] = []
        taken = 0
        while i < len(lines) and not _HUNK.match(lines[i]):
            line = lines[i]
            mark, body = line[:1], line[1:]
            if mark == "\\":  # "\ No newline at end of file": about the line before it
                if old_part and old_part[-1].endswith("\n") and lines[i - 1][:1] in (" ", "-"):
                    old_part[-1] = old_part[-1][:-1]
            elif mark in (" ", "-"):
                old_part.append(body)
            if mark in (" ", "+"):
                taken += 1
            i += 1
        if taken != count or at + taken > len(new_lines):
            return None
        out.extend(old_part)
        at += taken
    out.extend(new_lines[at:])
    return "".join(out)


# ---------------------------------------------------------------- lint (new findings)


def _lintgate_languages(code: Path, changed: list[str]) -> tuple[list[str], list[str]]:
    """(languages lintgate can lint here, why others cannot), for the changed files."""
    gate = kit.lintgate_module()
    wanted = {gate.language_of(p) for p in changed} - {None}
    runnable, missing = [], []
    for language in sorted(wanted):
        absent = []
        for name, _fn, needs in gate.LANGUAGES[language][1]:
            needs = (needs,) if isinstance(needs, str) else needs
            if needs and not any((code / n).exists() for n in needs):
                continue  # not configured here: lintgate skips it
            if name == "ktlint" and not _ktlint_set_up(code):
                continue
            if not any(tools.find(alt) for alt in (name, *gate.ALTERNATIVE_NAMES.get(name, ()))):
                absent.append(name)
        if absent:
            missing.append(f"{language} ({', '.join(absent)} not installed)")
        else:
            runnable.append(language)
    return runnable, missing


def _ktlint_set_up(code: Path) -> bool:
    for pattern in ("**/.editorconfig", "**/*.gradle", "**/*.gradle.kts", "**/*.versions.toml"):
        for path in code.glob(pattern):
            try:
                if "ktlint" in path.read_text(encoding="utf-8", errors="replace").lower():
                    return True
            except OSError:
                continue
    return False


def _git(repo: Path, work: Path, *args: str) -> None:
    done = _run(
        [
            "git",
            "-c",
            "user.name=osaid-review",
            "-c",
            "user.email=review@osaid-review.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        work,
        cwd=repo,
    )
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed")


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def lint(work: Path, code: Path, files: list[FileChange], tiers_file: Path) -> dict[str, Any]:
    name = "lint (new findings)"
    if tools.find("git") is None:
        return _check(name, NOT_RUN, "git is not installed, which the kit's lintgate needs")
    gate = kit.lintgate_module()
    changed = [c for c in files if c.status != "removed" and gate.language_of(c.path)]
    unpatched = [c.path for c in changed if c.patch is None and c.status != "added"]
    changed = [c for c in changed if c.path not in unpatched]
    live = set(_live(code, changed))
    changed = [c for c in changed if c.path in live]
    if not changed:
        return _check(name, PASS, "no changed file is one lintgate lints" + _left(unpatched))
    runnable, missing = _lintgate_languages(code, [c.path for c in changed])
    if not runnable:
        return _check(name, NOT_RUN, "no linter installed for " + "; ".join(missing))
    repo = work / "lint"
    shutil.rmtree(repo, ignore_errors=True)
    repo.mkdir(parents=True)
    configs = [p for p in gate.CONFIG_FILES if (code / p).is_file()]
    patches = {c.path: c for c in files}
    try:
        _git(repo, work, "init", "-q")
        # the base: each changed file as it was (an added one absent), and the configurations
        for path in configs:
            change = patches.get(path)
            text = (code / path).read_text(encoding="utf-8", errors="replace")
            if change is not None and change.status == "added":
                continue
            if change is not None and change.patch is not None:
                text = reverse_patch(text, change.patch)
                if text is None:
                    continue
            _write(repo, path, text)
        for change in changed:
            if change.status in ("added", "renamed", "copied"):
                continue  # all new, as lintgate counts a rename
            before = reverse_patch(
                (code / change.path).read_text(encoding="utf-8", errors="replace"),
                change.patch or "",
            )
            if before is not None:
                _write(repo, change.path, before)
        _git(repo, work, "add", "-A")
        _git(repo, work, "commit", "-q", "--allow-empty", "-m", "base")
        _git(repo, work, "tag", "review-base")
        for path in [*configs, *(c.path for c in changed)]:
            _write(repo, path, (code / path).read_text(encoding="utf-8", errors="replace"))
        _git(repo, work, "add", "-A")
        _git(repo, work, "commit", "-q", "--allow-empty", "-m", "head")
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return _check(name, FAIL, "the files could not be laid out for lintgate")
    out = work / "lintgate.json"
    env_tiers = {"REVIEW_TIERS": str(tiers_file)}
    command = [
        sys.executable,
        str(kit.lintgate()),
        "--base",
        "review-base",
        "--mode",
        "adopt",
        "--languages",
        ",".join(runnable),
        "--json",
        str(out),
    ]
    try:
        # the kit's script, with our arguments
        done = subprocess.run(  # noqa: S603
            command,
            cwd=repo,
            env={**tool_env(work), **env_tiers},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.REVIEW_TOOL_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return _check(name, FAIL, f"lintgate took longer than {settings.REVIEW_TOOL_SECONDS} s")
    found = []
    if out.exists():
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
            found = [
                {
                    "path": str(f.get("path", "")),
                    "line": int(f.get("line") or 0),
                    "rule": f"{f.get('tool', '')} {f.get('rule', '')}".strip(),
                    "message": str(f.get("message", ""))[:300],
                }
                for f in data.get("new_findings", [])
                if isinstance(f, dict)
            ]
        except (ValueError, TypeError):
            return _check(name, FAIL, "lintgate wrote output that could not be read")
    note = _left(unpatched) + (f"; not run for {'; '.join(missing)}" if missing else "")
    if done.returncode == 0:
        return _check(name, PASS, _last_line(done) + note)
    if done.returncode == 1:
        return _check(name, FAIL, f"lintgate: {len(found)} new finding(s)" + note, found)
    return _check(name, FAIL, (_last_line(done) or "lintgate failed") + note)


def _left(unpatched: list[str]) -> str:
    return f"; {len(unpatched)} file(s) without a patch from GitHub not linted" if unpatched else ""


# ---------------------------------------------------------------- semgrep (kit rules)


def semgrep(work: Path, code: Path, files: list[FileChange]) -> dict[str, Any]:
    name = "semgrep (kit rules)"
    program = tools.find("semgrep")
    if program is None:
        return _check(name, NOT_RUN, "semgrep is not installed")
    live = _live(code, files)
    if not live:
        return _check(name, PASS, "no changed file to scan")
    command = [
        program,
        "scan",
        "--metrics=off",
        "--disable-version-check",
        "--quiet",
        "--json",
        "--config",
        str(kit.semgrep_rules()),
        *(str(code / p) for p in live),
    ]
    try:
        done = _run(command, work)
    except subprocess.TimeoutExpired:
        return _check(name, FAIL, f"semgrep took longer than {settings.REVIEW_TOOL_SECONDS} s")
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return _check(name, FAIL, "semgrep printed output that is not JSON")
    if done.returncode not in (0, 1) or not isinstance(data, dict):
        return _check(name, FAIL, f"semgrep failed ({done.returncode})")
    found = [
        {
            "path": _relative(str(r.get("path", "")), code),
            "line": int((r.get("start") or {}).get("line") or 0),
            "rule": str(r.get("check_id", "")).rsplit(".", 1)[-1],
            "message": str((r.get("extra") or {}).get("message", ""))[:300],
        }
        for r in data.get("results", [])
        if isinstance(r, dict)
    ]
    if found:
        return _check(name, FAIL, f"semgrep: {len(found)} finding(s) with the kit's rules", found)
    return _check(name, PASS, f"semgrep: {len(live)} file(s), no findings")


def _relative(path: str, code: Path) -> str:
    prefix = str(code).rstrip("/") + "/"
    return path[len(prefix) :] if path.startswith(prefix) else path


# ---------------------------------------------------------------- secrets (trufflehog)


def trufflehog(work: Path, code: Path, files: list[FileChange]) -> dict[str, Any]:
    name = "secrets (trufflehog)"
    program = tools.find("trufflehog")
    if program is None:
        return _check(name, NOT_RUN, "trufflehog is not installed")
    live = _live(code, files)
    if not live:
        return _check(name, PASS, "no changed file to scan")
    command = [
        program,
        "filesystem",
        "--no-update",
        "--no-verification",
        "--json",
        "--config",
        str(kit.trufflehog_config()),
        *(str(code / p) for p in live),
    ]
    try:
        done = _run(command, work)
    except subprocess.TimeoutExpired:
        return _check(name, FAIL, f"trufflehog took longer than {settings.REVIEW_TOOL_SECONDS} s")
    if done.returncode != 0:
        return _check(name, FAIL, f"trufflehog failed ({done.returncode})")
    found = []
    for line in done.stdout.splitlines():
        try:
            r = json.loads(line)
            where = r["SourceMetadata"]["Data"]["Filesystem"]
        except (ValueError, KeyError, TypeError):
            continue
        # where it is and what kind, never the value
        found.append(
            {
                "path": _relative(str(where.get("file", "")), code),
                "line": int(where.get("line") or 0),
                "rule": str(r.get("DetectorName", "")),
                "message": "a possible secret (not verified)",
            }
        )
    if found:
        return _check(name, FAIL, f"secret scan: {len(found)} finding(s)", found)
    return _check(name, PASS, "secret scan: 0 findings")


# ---------------------------------------------------------------- vulnerabilities (trivy)


def trivy(work: Path, code: Path, files: list[FileChange]) -> dict[str, Any]:
    name = "vulnerabilities (trivy)"
    program = tools.find("trivy")
    if program is None:
        return _check(name, NOT_RUN, "trivy is not installed")
    cache = tools.trivy_cache()
    if not (cache / "db" / "trivy.db").is_file():
        return _check(
            name,
            NOT_RUN,
            "no vulnerability database in REVIEW_TRIVY_CACHE_DIR (deploy/tools/install.py puts "
            "one there); none is downloaded during a review",
        )
    changed = set(_live(code, files))
    if not changed:
        return _check(name, PASS, "no changed file to scan")
    ignore = work / "trivyignore-empty"
    ignore.write_text("", encoding="utf-8")
    command = [
        program,
        "fs",
        "--quiet",
        "--cache-dir",
        str(cache),
        "--cache-backend",
        "memory",  # nothing written beside the database, which may be read-only
        "--skip-db-update",
        "--skip-java-db-update",
        "--skip-check-update",
        "--offline-scan",
        "--config",
        str(kit.trivy_config()),
        "--ignorefile",
        str(ignore),
        "--format",
        "json",
        "--exit-code",
        "0",
        str(code),
    ]
    try:
        done = _run(command, work)
    except subprocess.TimeoutExpired:
        return _check(name, FAIL, f"trivy took longer than {settings.REVIEW_TOOL_SECONDS} s")
    if done.returncode != 0:
        return _check(name, FAIL, f"trivy failed ({done.returncode})")
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return _check(name, FAIL, "trivy printed output that is not JSON")
    found = []
    for result in data.get("Results") or []:
        target = str(result.get("Target", ""))
        if target not in changed:
            continue
        for kind, key in (
            ("vulnerability", "Vulnerabilities"),
            ("misconfiguration", "Misconfigurations"),
            ("secret", "Secrets"),
        ):
            for item in result.get(key) or []:
                found.append(
                    {
                        "path": target,
                        "line": int(item.get("StartLine") or 0),
                        "rule": str(
                            item.get("VulnerabilityID")
                            or item.get("ID")
                            or item.get("RuleID")
                            or kind
                        ),
                        "message": f"{item.get('Severity', '')} {kind}".strip(),
                    }
                )
    if found:
        return _check(name, FAIL, f"trivy: {len(found)} finding(s) in changed files", found)
    return _check(name, PASS, "trivy: no high or critical findings in changed files")


# ---------------------------------------------------------------- all of them


def run_all(work: Path, code: Path, files: list[FileChange], tiers_file: Path) -> list[dict]:
    """The static checks. The tests entry is the pull request's own CI (reviews.ci): no test is
    run here, since that would run the pull request's code."""
    return [
        lint(work, code, files, tiers_file),
        trufflehog(work, code, files),
        semgrep(work, code, files),
        trivy(work, code, files),
    ]


def blob_of(path: Path) -> str:
    """git's blob id of a file's content, as the kit records it."""
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
