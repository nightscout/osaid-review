"""Which repositories a project covers: its root, the repositories its root includes as
submodules (with `discover = "gitmodules"`) and its extra repositories. Nothing is listed here
by hand. What `.gitmodules` said is kept for an hour, as rows pointing at each repository's
Repository row; a discovered repository is given by the name its row has now (which, after a
rename GitHub has told of, is not the one `.gitmodules` still has)."""

import re
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction

from github import GitHubUnavailable, NotFound, get_gateway
from github.gateway import Gateway
from registry import get_registry
from registry.model import Project, Registry, same_repo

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


def _cached(project: Project) -> tuple[bool, list[str]]:
    """(fresh, discovered repositories) from the saved rows. Fresh means: rows exist, none is
    older than the cache lifetime and they were saved for the config as it is now."""
    rows = list(
        ProjectRepo.objects.filter(project=project.key).select_related("repository").order_by("id")
    )
    discovered = [r.repository.full_name for r in rows if r.source == "gitmodules"]
    if not rows:
        return False, discovered
    oldest = min(r.discovered_at for r in rows)
    fresh = clock.now() - oldest < timedelta(seconds=settings.PULLS_DISCOVERY_SECONDS)
    return fresh and _same_config(project, rows), discovered


def _same_config(project: Project, rows: list[ProjectRepo]) -> bool:
    """Whether the saved rows were saved for the repositories the config names now. A repository
    renamed since is still the one the config names by its old name."""
    configured = _configured(project)
    saved = {r.repository_id: r.repository.full_name.lower() for r in rows if r.source == "config"}
    if set(saved.values()) == set(configured):
        return True
    found = repositories.named_many(configured.values())
    return len(found) == len(configured) and {r.pk for r in found.values()} == set(saved)


def _save(project: Project, discovered: list[str]) -> list[str]:
    """Save what the project lists. Returns the discovered repositories, by their names now."""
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
            listed[row.pk] = ProjectRepo(repository=row, role="other", source="gitmodules")
            names.append(row.full_name)
    for entry in listed.values():
        entry.project = project.key
        entry.discovered_at = now
    with transaction.atomic():
        ProjectRepo.objects.filter(project=project.key).delete()
        ProjectRepo.objects.bulk_create(listed.values())
    return names


def discovered_repos(project: Project, gateway: Gateway | None = None) -> tuple[str, ...]:
    """The repositories found in the root's `.gitmodules` at the project's base branch (not
    including the root and the extra ones). Cached; if GitHub cannot be reached, the saved list
    is used however old it is."""
    if project.discover != "gitmodules":
        return ()
    fresh, saved = _cached(project)
    if fresh:
        return tuple(saved)
    gateway = gateway or get_gateway()
    try:
        text = gateway.read_file(project.root, ".gitmodules", project.base_branch)
    except GitHubUnavailable:
        return tuple(saved)
    except NotFound:
        text = None  # unreadable root: nothing to discover, and nothing to retry for an hour
    found = [r for r in parse_gitmodules(text or "") if not same_repo(r, project.root)]
    return tuple(_save(project, found))


def discovered_map(
    registry: Registry | None = None, gateway: Gateway | None = None
) -> dict[str, tuple[str, ...]]:
    """Project key to the repositories discovered for it, for every project."""
    registry = registry or get_registry()
    return {p.key: discovered_repos(p, gateway) for p in registry.projects}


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
