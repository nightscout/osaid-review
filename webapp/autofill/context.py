"""What the agent reads, written into its work folder before it starts:

    context/pr.md             the pull request: title, description, refs and commits, the files
    context/pr.diff           every file's changes, whole
    context/previous-runs.md  every earlier test of the pull request, and what it found
    context/facts.md          the strategy's facts file
    code/                     the repository at the head commit, from GitHub's tarball,
                              unpacked as it downloads

The pull request's own files that Claude Code could read as instructions or settings (`.claude/`
folders, CLAUDE.md, CLAUDE.local.md, AGENTS.md) are deleted from code/ before the agent starts.
Everything here is the author's text, which the agent is told is data.
"""

import contextlib
import logging
import os
import shutil
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from github import NotFound
from github.client import DownloadTooLarge
from github.gateway import FileChange, FileList, Gateway, PullDetail
from registry.loader import facts_file
from registry.model import Strategy
from runs.models import TestRun

logger = logging.getLogger(__name__)

TARBALL_MAX_BYTES = 200 * 1024 * 1024
EXTRACTED_MAX_BYTES = 1024 * 1024 * 1024
EXTRACTED_MAX_FILES = 100_000
CHUNK = 64 * 1024
# Files Claude Code reads as instructions or settings, wherever they are (compared lower-case)
UNSAFE_FILES = frozenset({"claude.md", "claude.local.md", "agents.md"})
UNSAFE_FOLDERS = frozenset({".claude"})


class ContextError(Exception):
    """Gathering failed, with a sentence the person reads."""


# ---------------------------------------------------------------- the pull request


def pr_text(
    detail: PullDetail, commits, files, *, project: str, strategy: Strategy, role: str
) -> str:
    info = detail.info
    base_sha = commits[0].parents[0] if commits and commits[0].parents else ""
    head_repo = info.head_repo or "(a repository that has been deleted)"
    lines = [
        f"# {info.title}",
        "",
        f"Pull request {info.repo}#{info.number}: {info.html_url}",
        f"Author: {info.author_login} ({info.author_association.lower().replace('_', ' ')})",
        f"Base: {info.base_ref}"
        + (f" (its first commit's parent: {base_sha})" if base_sha else ""),
        f"Head: {head_repo} {info.head_ref} at {info.head_sha}",
        f"State: {'draft' if info.draft else info.state}"
        + (f"; labels: {', '.join(info.labels)}" if info.labels else ""),
        f"Test: {project} {strategy.label}. This repository's role in the project: "
        + ("the project's own repository" if role == "root" else "one the app is built with"),
        "",
        "## Description",
        "",
        info.body.strip() or "(none)",
        "",
        f"## Commits ({len(commits)})",
        "",
    ]
    for commit in commits:
        title, _, rest = commit.message.partition("\n")
        lines.append(f"- {commit.sha[:10]} {title}")
        lines += [f"  {line}" for line in rest.strip().splitlines()]
    added = sum(f.additions for f in files.files)
    removed = sum(f.deletions for f in files.files)
    lines += ["", f"## Changed files ({len(files.files)}, +{added} -{removed})", ""]
    if not files.complete:
        lines.append("GitHub listed only these; the pull request changes more.")
    for change in files.files:
        moved = f" (from {change.previous_path})" if change.previous_path else ""
        lines.append(
            f"- {change.status} {change.path}{moved} +{change.additions} -{change.deletions}"
        )
    return "\n".join(lines) + "\n"


def _diff_of(change: FileChange) -> str:
    old = change.previous_path or change.path
    head = [f"diff --git a/{old} b/{change.path}"]
    if change.status == "added":
        head += ["new file", "--- /dev/null", f"+++ b/{change.path}"]
    elif change.status == "removed":
        head += ["deleted file", f"--- a/{old}", "+++ /dev/null"]
    else:
        if change.previous_path:
            head += [f"rename from {old}", f"rename to {change.path}"]
        head += [f"--- a/{old}", f"+++ b/{change.path}"]
    body = (
        change.patch if change.patch is not None else "(GitHub sent no patch: binary, or too large)"
    )
    return "\n".join(head) + "\n" + body.rstrip("\n") + "\n"


def diff_text(files) -> str:
    text = "".join(_diff_of(change) for change in files.files)
    if not files.complete:
        text = "# GitHub listed only some of the files; this is the diff of those.\n" + text
    return text or "(no changes)\n"


def previous_runs_text(pull_id: int) -> str:
    runs = list(TestRun.objects.filter(pull_id=pull_id).order_by("created_at", "id"))
    if not runs:
        return "No earlier tests of this pull request.\n"
    lines = [f"# Earlier tests of this pull request ({len(runs)}, oldest first)", ""]
    for run in runs:
        tested = ", ".join(
            f"{entry.get('repo', '?')}@{str(entry.get('sha', ''))[:10]}"
            for entry in run.tested or ()
        )
        lines += [
            f"## Run {run.pk}: {run.title_line}, {run.runner_label or run.runner_key}",
            "",
            f"Started {run.created_at:%Y-%m-%d %H:%M} UTC, of commit {run.head_sha_at_request}"
            + (f"; it says it tested {tested}" if tested else ""),
            f"State: {run.state_label}"
            + (f"; verdict: {run.verdict_display[0]}" if run.verdict else ""),
            "Options: "
            + (
                ", ".join(f"{o['label']}: {o['value_label']}" for o in run.options or ())
                or "(none)"
            ),
            "Field values: "
            + (", ".join(f"{k}={v!r}" for k, v in (run.field_values or {}).items()) or "(none)"),
            "",
            "What it was asked to test:",
            "",
            run.instructions.strip() or "(nothing extra)",
            "",
            "What it found:",
            "",
            (run.summary.strip() or run.failure_reason.strip() or "(no summary)"),
            "",
        ]
    return "\n".join(lines)


def write_context(
    work: Path,
    gateway: Gateway,
    *,
    repo: str,
    number: int,
    pull_id: int,
    project: str,
    strategy: Strategy,
    role: str,
    detail: PullDetail | None = None,
) -> tuple[PullDetail, FileList]:
    """Writes context/ and returns the pull request as GitHub has it now (`detail`, when the
    caller has just read it), and its files. Raises the gateway's GitHubUnavailable or
    NotFound."""
    folder = work / "context"
    folder.mkdir(parents=True, exist_ok=True)
    if detail is None:
        detail = gateway.get_pull_detail(repo, number)
    commits = gateway.pull_commits(repo, number)
    files = gateway.pull_files(repo, number)
    (folder / "pr.md").write_text(
        pr_text(detail, commits, files, project=project, strategy=strategy, role=role),
        encoding="utf-8",
    )
    (folder / "pr.diff").write_text(diff_text(files), encoding="utf-8")
    (folder / "previous-runs.md").write_text(previous_runs_text(pull_id), encoding="utf-8")
    if strategy.autofill is not None:
        shutil.copyfile(facts_file(strategy.autofill), folder / "facts.md")
    return detail, files


# ---------------------------------------------------------------- the code


def scrub(code: Path) -> list[str]:
    """Deletes the files and folders Claude Code would read as instructions or settings. Returns
    what it deleted, relative to `code`."""
    removed = []
    for here, folders, files in os.walk(code):
        base = Path(here)
        for name in list(folders):
            if name.lower() in UNSAFE_FOLDERS:
                target = base / name
                if target.is_symlink():
                    target.unlink()
                else:
                    shutil.rmtree(target)
                folders.remove(name)
                removed.append(str(target.relative_to(code)))
        for name in files:
            if name.lower() in UNSAFE_FILES:
                (base / name).unlink()
                removed.append(str((base / name).relative_to(code)))
    return sorted(removed)


def _unpack(stream: BinaryIO, work: Path) -> Path:
    """The gzipped tarball read from `stream` as it arrives, unpacked into work/code (its one top
    folder, GitHub's owner-repo-sha, becomes code/). `filter="data"` refuses absolute paths, links
    out of the folder and device files."""
    staging = work / "unpack"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    count = size = 0
    try:
        with tarfile.open(fileobj=stream, mode="r|*") as archive:
            for member in archive:
                count += 1
                size += max(member.size, 0)
                if count > EXTRACTED_MAX_FILES:
                    raise ContextError("The repository has too many files to read.")
                if size > EXTRACTED_MAX_BYTES:
                    raise ContextError("The repository is too large to read.")
                archive.extract(member, staging, filter="data")
    except (tarfile.TarError, OSError) as error:
        logger.warning("autofill: the tarball did not unpack: %s", type(error).__name__)
        raise ContextError("GitHub's copy of the code could not be unpacked.") from None
    top = [entry for entry in staging.iterdir()]
    source = top[0] if len(top) == 1 and top[0].is_dir() and not top[0].is_symlink() else staging
    code = work / "code"
    shutil.rmtree(code, ignore_errors=True)
    source.rename(code)
    shutil.rmtree(staging, ignore_errors=True)
    return code


class _Counted:
    """The pipe's writing end, counting what goes through."""

    def __init__(self, out: BinaryIO) -> None:
        self.out = out
        self.written = 0

    def write(self, data: bytes) -> int:
        self.out.write(data)
        self.written += len(data)
        return len(data)


@dataclass(frozen=True)
class Code:
    """What write_code fetched: the tarball's size, and what scrubbing deleted."""

    size: int
    removed: list[str]


def _fetch(gateway: Gateway, source: str, sha: str, work: Path) -> int:
    """One repository's tarball, downloaded into a pipe that a thread unpacks as it arrives.
    Returns the tarball's size. Raises the gateway's errors first (an unpacking that failed
    because the download stopped says nothing more), then the unpacking's."""
    read_end, write_end = os.pipe()
    reader, writer = os.fdopen(read_end, "rb"), os.fdopen(write_end, "wb")
    counted = _Counted(writer)
    unpacked: dict[str, Exception] = {}

    def unpack() -> None:
        try:
            _unpack(reader, work)
            while reader.read(CHUNK):  # the gzip trailer and padding, so the download ends well
                pass
        except Exception as error:  # raised in the downloading thread, below
            unpacked["error"] = error
        finally:
            reader.close()  # a download still writing then stops (BrokenPipeError)

    thread = threading.Thread(target=unpack, name="autofill-unpack", daemon=True)
    thread.start()
    downloaded: Exception | None = None
    try:
        gateway.download_tarball(source, sha, TARBALL_MAX_BYTES, counted)
    except BrokenPipeError as error:  # the unpacking stopped first: its error says why
        downloaded = error
    except Exception:
        _close(writer)
        thread.join()
        raise
    _close(writer)
    thread.join()
    if "error" in unpacked:
        raise unpacked["error"]
    if downloaded is not None:
        raise ContextError("GitHub's copy of the code could not be unpacked.")
    return counted.written


def _close(writer: BinaryIO) -> None:
    with contextlib.suppress(OSError):  # nothing reads any more
        writer.close()


def write_code(work: Path, gateway: Gateway, *, repo: str, head_repo: str, sha: str) -> Code:
    """Downloads the head commit (from the head repository when the pull request has one, else
    from its own repository, which has every pull request's commits too), unpacking it into
    work/code as it arrives, and scrubs it."""
    size = None
    for source in dict.fromkeys(name for name in (head_repo, repo) if name):
        try:
            size = _fetch(gateway, source, sha, work)
            break
        except NotFound:
            continue
        except DownloadTooLarge:
            raise ContextError("The repository is too large to download.") from None
    if size is None:
        raise ContextError("GitHub would not give the code of the pull request's head commit.")
    return Code(size=size, removed=scrub(work / "code"))
