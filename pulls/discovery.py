"""Which repositories a project covers: its root, the repositories its root includes as
submodules (with `discover = "gitmodules"`) and its extra repositories. Nothing is listed here
by hand. What `.gitmodules` said is kept for an hour."""

import re
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction

from github import GitHubUnavailable, NotFound, get_gateway
from github.gateway import Gateway
from registry import get_registry
from registry.model import Project, Registry, same_repo

from . import clock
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
    rows = list(ProjectRepo.objects.filter(project=project.key).order_by("id"))
    discovered = [r.repo for r in rows if r.source == "gitmodules"]
    if not rows:
        return False, discovered
    oldest = min(r.discovered_at for r in rows)
    fresh = clock.now() - oldest < timedelta(seconds=settings.PULLS_DISCOVERY_SECONDS)
    saved_config = {r.repo.lower() for r in rows if r.source == "config"}
    return fresh and saved_config == set(_configured(project)), discovered


def _save(project: Project, discovered: list[str]) -> None:
    now = clock.now()
    rows = [
        ProjectRepo(
            project=project.key,
            repo=repo,
            role=project.role_of(repo) or "other",
            source="config",
            discovered_at=now,
        )
        for repo in _configured(project).values()
    ]
    rows += [
        ProjectRepo(
            project=project.key, repo=repo, role="other", source="gitmodules", discovered_at=now
        )
        for repo in discovered
        if project.role_of(repo) is None
    ]
    with transaction.atomic():
        ProjectRepo.objects.filter(project=project.key).delete()
        ProjectRepo.objects.bulk_create(rows)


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
    _save(project, found)
    return tuple(found)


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
