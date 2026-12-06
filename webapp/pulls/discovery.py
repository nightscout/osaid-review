"""Which repositories a project covers: its root, the repositories found for it (with
`discover = "gitmodules"`, the ones its root includes as submodules; with `discover = "org"`,
every other repository of its root's owner, archived ones left out) and its extra repositories.
Nothing is listed here by hand. The root and the extra ones come from the config, always as it is
now. What was found is what manage.py housekeeping last read (`refresh`, every 6 hours), saved as
rows pointing at each repository's Repository row; a page never asks GitHub for it itself. A
discovered repository is given by the name its row has now (which, after a rename GitHub has told
of, may not be the one `.gitmodules` still has)."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from django.db import transaction

from github import NotFound, get_gateway
from github.gateway import Gateway
from registry import get_registry
from registry.model import DISCOVERING_MODES, Project, Registry, same_repo

from . import clock, repositories
from .models import ProjectRepo

_NAME = r"([A-Za-z0-9_.-]+)"
# github.com over https, http, git or ssh (with or without a user), or as git@github.com:owner/name
GITHUB_URL = re.compile(
    rf"(?:(?:https?|git|ssh)://(?:git@)?github\.com/|git@github\.com:){_NAME}/{_NAME}",
    re.IGNORECASE,
)
URL_LINE = re.compile(r"^\s*url\s*=\s*(.*?)\s*$", re.IGNORECASE)
BRANCH_LINE = re.compile(r"^\s*branch\s*=\s*(.*?)\s*$", re.IGNORECASE)
SECTION_LINE = re.compile(r"^\s*\[")
# `branch = .` in .gitmodules: the superproject's own branch
SAME_BRANCH = "."


@dataclass(frozen=True)
class RepoEntry:
    repo: str
    role: str  # root | other
    # The branches the project's pull requests in this repository are into, when the project
    # uses it as a submodule that follows a branch (`branch =` in .gitmodules); empty: any
    branches: tuple[str, ...] = ()


def github_repo(url: str) -> str | None:
    """ "owner/name" for a github.com repository URL, or None for anything else (another host,
    a relative path, a URL with more or less than two path segments)."""
    url = url.strip().strip("\"'")
    match = GITHUB_URL.fullmatch(url.removesuffix("/").removesuffix(".git").removesuffix("/"))
    if match is None:
        return None
    owner, name = match.groups()
    if name in (".", "..") or owner in (".", ".."):
        return None
    return f"{owner}/{name}"


def parse_submodules(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Every github.com repository named by a `url =` line, once each (compared without regard
    to case), in file order, with the branches its submodules follow (`branch =`, in file
    order). A repository with no branch named in one of its submodules has none: it follows
    its default branch, and nothing is known to narrow it by."""
    sections: list[tuple[str | None, str]] = []
    repo: str | None = None
    branch = ""
    started = False

    def flush() -> None:
        if started and repo is not None:
            sections.append((repo, branch))

    for line in text.splitlines():
        if SECTION_LINE.match(line):
            flush()
            repo, branch, started = None, "", True
            continue
        url = URL_LINE.match(line)
        if url is not None:
            if started and repo is not None:  # no header between two urls: a section each
                flush()
                branch = ""
            repo, started = github_repo(url.group(1)), True
            continue
        named = BRANCH_LINE.match(line)
        if named is not None:
            branch = named.group(1).strip().strip("\"'")
    flush()
    found: dict[str, tuple[str, list[str] | None]] = {}
    for name, branch in sections:
        key = name.lower()
        _, branches = found.setdefault(key, (name, []))
        if branches is None:
            continue
        if not branch:
            found[key] = (found[key][0], None)  # one submodule follows the default branch
        elif branch not in branches:
            branches.append(branch)
    return [(name, tuple(branches or ())) for name, branches in found.values()]


def parse_gitmodules(text: str) -> list[str]:
    """Every github.com repository named by a `url =` line, once each (compared without regard
    to case), in file order."""
    return [name for name, _ in parse_submodules(text)]


def _configured(project: Project) -> dict[str, str]:
    """The repositories the config names, lower-cased name to name as written."""
    names = {project.root.lower(): project.root}
    for repo in project.extra_repos:
        names.setdefault(repo.lower(), repo)
    return names


def _saved(project: Project) -> list[str]:
    """The repositories the last refresh found for the project's discover mode, by their names
    now."""
    rows = ProjectRepo.objects.filter(project=project.key, source=project.discover)
    return [r.repository.full_name for r in rows.select_related("repository").order_by("id")]


def _save(project: Project, discovered: list[tuple[str, tuple[str, ...]]]) -> list[str]:
    """Save what the project lists. `discovered` is each found repository with the branches the
    project follows it on (none: any). Returns the discovered repositories, by their names now.
    Each discovered one is saved with the project's discover mode as its source."""
    now = clock.now()
    configured = list(_configured(project).values())
    found = [(repo, branches) for repo, branches in discovered if project.role_of(repo) is None]
    rows = repositories.for_names(configured + [repo for repo, _ in found])
    listed: dict[int, ProjectRepo] = {}
    for repo in configured:
        row = rows[repo.lower()]
        role = project.role_of(repo) or "other"
        listed.setdefault(row.pk, ProjectRepo(repository=row, role=role, source="config"))
    names = []
    for repo, branches in found:
        row = rows[repo.lower()]
        if row.pk not in listed:
            listed[row.pk] = ProjectRepo(
                repository=row, role="other", source=project.discover, branches=list(branches)
            )
            names.append(row.full_name)
    for entry in listed.values():
        entry.project = project.key
        entry.discovered_at = now
    with transaction.atomic():
        ProjectRepo.objects.filter(project=project.key).delete()
        ProjectRepo.objects.bulk_create(listed.values())
    return names


def discovered_repos(project: Project, gateway: Gateway | None = None) -> tuple[str, ...]:
    """The repositories found for the project (not including the root and the extra ones), as
    the last refresh saved them. Never asks GitHub: before the first refresh there are none.
    (`gateway` is not used; it is accepted so callers need not change.)"""
    if project.discover not in DISCOVERING_MODES:
        return ()
    return tuple(_saved(project))


def _from_gitmodules(project: Project, gateway: Gateway) -> list[tuple[str, tuple[str, ...]]]:
    """The github.com repositories in the root's `.gitmodules` at its base branch, each with the
    branches its submodules follow (`branch = .` is the root's own base branch). An unreadable
    root or no file lists nothing."""
    try:
        text = gateway.read_file(project.root, ".gitmodules", project.base_branch)
    except NotFound:
        text = None
    return [
        (
            repo,
            tuple(dict.fromkeys(project.base_branch if b == SAME_BRANCH else b for b in branches)),
        )
        for repo, branches in parse_submodules(text or "")
        if not same_repo(repo, project.root)
    ]


def _from_owner(project: Project, gateway: Gateway) -> list[tuple[str, tuple[str, ...]]]:
    """Every repository of the root's owner the app can read, archived ones left out. An owner
    it can read nothing of lists nothing. No branch narrows any of them."""
    owner = project.root.split("/", 1)[0]
    try:
        found = gateway.list_owner_repos(owner)
    except NotFound:
        return []
    names = [
        info.full_name
        for info in found
        if not info.archived and not same_repo(info.full_name, project.root)
    ]
    return [(name, ()) for name in sorted(names, key=str.lower)]


def refresh(project: Project, gateway: Gateway | None = None) -> tuple[str, ...]:
    """Find the project's repositories now and save them (housekeeping). Raises
    GitHubUnavailable, leaving the saved list as it was."""
    if project.discover not in DISCOVERING_MODES:
        return tuple(_save(project, []))
    gateway = gateway or get_gateway()
    if project.discover == "org":
        found = _from_owner(project, gateway)
    else:
        found = _from_gitmodules(project, gateway)
    return tuple(_save(project, found))


def discovered_map(
    registry: Registry | None = None, gateway: Gateway | None = None
) -> dict[str, tuple[str, ...]]:
    """Project key to the repositories discovered for it, for every project."""
    registry = registry or get_registry()
    return {p.key: discovered_repos(p) for p in registry.projects}


def _saved_branches(project: Project) -> dict[str, tuple[str, ...]]:
    """The branches the last refresh found for each discovered repository that follows one,
    keyed by its name now, lower-cased."""
    rows = (
        ProjectRepo.objects.filter(project=project.key, source=project.discover)
        .exclude(branches=[])
        .select_related("repository")
    )
    return {r.repository.full_name.lower(): tuple(r.branches) for r in rows}


def branches_map(registry: Registry | None = None) -> dict[str, dict[str, tuple[str, ...]]]:
    """Project key to the branches it follows its discovered repositories on, for every project
    that discovers any (a repository that follows no branch is left out)."""
    registry = registry or get_registry()
    return {p.key: _saved_branches(p) for p in registry.projects if p.discover in DISCOVERING_MODES}


def project_repos(
    project: Project,
    discovered: tuple[str, ...] | None = None,
    branches: Mapping[str, tuple[str, ...]] | None = None,
) -> list[RepoEntry]:
    """Every repository the project covers: the root first, then the others by name. `branches`
    is what `branches_map` gives for the project (read when not given)."""
    if discovered is None:
        discovered = discovered_repos(project)
    if branches is None:
        branches = _saved_branches(project) if project.discover in DISCOVERING_MODES else {}
    names: dict[str, str] = {}
    for repo in (project.root, *project.extra_repos, *discovered):
        names.setdefault(repo.lower(), repo)
    entries = [
        RepoEntry(
            repo,
            project.role_of(repo, discovered=discovered) or "other",
            branches.get(repo.lower(), ()) if project.role_of(repo) is None else (),
        )
        for repo in names.values()
    ]
    return sorted(entries, key=lambda e: (e.role != "root", e.repo.lower()))
