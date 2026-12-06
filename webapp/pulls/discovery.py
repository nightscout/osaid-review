"""Which repositories a project covers: its root, the repositories found for it (with
`discover = "gitmodules"`, the ones its root includes as submodules; with `discover = "org"`,
every other repository of its root's owner, archived ones left out) and its extra repositories.
Nothing is listed here by hand. The root and the extra ones come from the config, always as it is
now. What was found is what manage.py housekeeping last read (`refresh`, every 6 hours), saved as
rows pointing at each repository's Repository row; a page never asks GitHub for it itself. A
discovered repository is given by the name its row has now (which, after a rename GitHub has told
of, may not be the one `.gitmodules` still has)."""

import re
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


@dataclass(frozen=True)
class RepoEntry:
    repo: str
    role: str  # root | other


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


def parse_gitmodules(text: str) -> list[str]:
    """Every github.com repository named by a `url =` line, once each (compared without regard
    to case), in file order."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        match = URL_LINE.match(line)
        if match is None:
            continue
        repo = github_repo(match.group(1))
        if repo is not None:
            found.setdefault(repo.lower(), repo)
    return list(found.values())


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


def _save(project: Project, discovered: list[str]) -> list[str]:
    """Save what the project lists. Returns the discovered repositories, by their names now.
    Each discovered one is saved with the project's discover mode as its source."""
    now = clock.now()
    configured = list(_configured(project).values())
    found = [repo for repo in discovered if project.role_of(repo) is None]
    rows = repositories.for_names(configured + found)
    listed: dict[int, ProjectRepo] = {}
    for repo in configured:
        row = rows[repo.lower()]
        role = project.role_of(repo) or "other"
        listed.setdefault(row.pk, ProjectRepo(repository=row, role=role, source="config"))
    names = []
    for repo in found:
        row = rows[repo.lower()]
        if row.pk not in listed:
            listed[row.pk] = ProjectRepo(repository=row, role="other", source=project.discover)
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


def _from_gitmodules(project: Project, gateway: Gateway) -> list[str]:
    """The github.com repositories in the root's `.gitmodules` at its base branch. An
    unreadable root or no file lists nothing."""
    try:
        text = gateway.read_file(project.root, ".gitmodules", project.base_branch)
    except NotFound:
        text = None
    return [r for r in parse_gitmodules(text or "") if not same_repo(r, project.root)]


def _from_owner(project: Project, gateway: Gateway) -> list[str]:
    """Every repository of the root's owner the app can read, archived ones left out. An owner
    it can read nothing of lists nothing."""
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
    return sorted(names, key=str.lower)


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


def project_repos(project: Project, discovered: tuple[str, ...] | None = None) -> list[RepoEntry]:
    """Every repository the project covers: the root first, then the others by name."""
    if discovered is None:
        discovered = discovered_repos(project)
    names: dict[str, str] = {}
    for repo in (project.root, *project.extra_repos, *discovered):
        names.setdefault(repo.lower(), repo)
    entries = [
        RepoEntry(repo, project.role_of(repo, discovered=discovered) or "other")
        for repo in names.values()
    ]
    return sorted(entries, key=lambda e: (e.role != "root", e.repo.lower()))
