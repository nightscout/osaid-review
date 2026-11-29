"""Which projects a repository belongs to, and in which role. One function, `resolve`.

A repository belongs to every project that lists it, in the role it is listed with. One that no
project lists belongs through its nearest ancestor (its parent, then that one's parent, at most
three steps) that some project lists, in the ancestor's role, to the projects that have
`forks = true`. The nearest listed ancestor wins, not the root of the fork network. What GitHub
said about the repository and its parents is saved, so the walk happens once.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings

from github import GitHubUnavailable, NotFound, RepoInfo, get_gateway
from github.gateway import Gateway
from registry import get_registry
from registry.model import Registry, same_repo

from . import clock, discovery
from .models import KnownRepo

MAX_STEPS = 3


@dataclass(frozen=True)
class Member:
    project: str  # key
    role: str  # root | other
    counts_as: str  # the project's repository it counts as: itself, or the ancestor


@dataclass(frozen=True)
class Resolution:
    repo: str  # in GitHub's case when it is known
    readable: bool  # False: private or not there, and osaid-review cannot tell which
    private: bool
    fork: bool
    parent: str
    members: tuple[Member, ...]

    @property
    def project_keys(self) -> tuple[str, ...]:
        return tuple(m.project for m in self.members)

    def member(self, project_key: str) -> Member | None:
        return next((m for m in self.members if m.project == project_key), None)


class Listings:
    """Which projects list which repository, from the config and what discovery found."""

    def __init__(self, registry: Registry, discovered: dict[str, tuple[str, ...]]) -> None:
        self.registry = registry
        self.discovered = discovered

    @classmethod
    def load(cls, registry: Registry | None = None, gateway: Gateway | None = None):
        registry = registry or get_registry()
        return cls(registry, discovery.discovered_map(registry, gateway))

    def listing(self, repo: str) -> list[Member]:
        members = []
        for project in self.registry.projects:
            role = project.role_of(repo, discovered=self.discovered.get(project.key, ()))
            if role is not None:
                members.append(Member(project.key, role, repo))
        return members

    def through(self, ancestor: str) -> list[Member]:
        """The members a fork of `ancestor` would be: those projects that list it and take
        forks."""
        return [m for m in self.listing(ancestor) if self.registry.project(m.project).forks]


def _members(chain: list[str], repo: str, listings: Listings) -> list[Member]:
    own = listings.listing(repo)
    if own:
        return own
    for ancestor in chain:
        if listings.listing(ancestor):
            return listings.through(ancestor)  # the nearest one decides, even if it gives none
    return []


def _walk(info: RepoInfo | None, listings: Listings, gateway: Gateway) -> tuple[list[str], str]:
    """The parents of a repository, nearest first, stopping at the first that a project lists.
    Returns (chain, nearest listed ancestor or "")."""
    chain: list[str] = []
    parent = info.parent if info else None
    while parent and len(chain) < MAX_STEPS:
        chain.append(parent)
        if listings.listing(parent):
            return chain, parent
        if len(chain) == MAX_STEPS:
            break
        try:
            parent = gateway.get_repo(parent).parent
        except NotFound:
            break
    return chain, ""


def _is_fresh(row: KnownRepo) -> bool:
    seconds = (
        settings.PULLS_KNOWN_REPO_SECONDS
        if row.readable
        else settings.PULLS_UNREADABLE_RECHECK_SECONDS
    )
    return clock.now() - row.resolved_at < timedelta(seconds=seconds)


def _result(row: KnownRepo, listings: Listings) -> Resolution:
    members = _members(list(row.chain), row.full_name, listings)
    return Resolution(
        repo=row.full_name,
        readable=row.readable,
        private=row.private,
        fork=row.fork,
        parent=row.parent,
        members=tuple(members),
    )


def saved(full_name: str, listings: Listings) -> Resolution | None:
    """What was last worked out for `full_name`, however old, without asking GitHub. None when
    nothing is saved."""
    row = KnownRepo.objects.filter(full_name__iexact=full_name).first()
    return _result(row, listings) if row is not None else None


def resolve(
    full_name: str,
    *,
    known: RepoInfo | None = None,
    listings: Listings | None = None,
    gateway: Gateway | None = None,
    live: bool = False,
) -> Resolution:
    """Which projects `full_name` belongs to. `known` is what GitHub already said about it (a
    public repository then needs no call). Raises GitHubUnavailable when GitHub cannot be
    reached and nothing is saved.

    `live` (the start of a run) asks GitHub whatever is saved and however fresh it is, so a
    repository made private, or moved, since it was saved is seen; and if GitHub cannot be
    reached it raises GitHubUnavailable instead of answering from what is saved."""
    gateway = gateway or get_gateway()
    listings = listings or Listings.load(gateway=gateway)
    row = KnownRepo.objects.filter(full_name__iexact=full_name).first()
    if row is not None and not live and _is_fresh(row):
        return _result(row, listings)

    readable = True
    info = known
    try:
        if known is None or known.private:
            info = gateway.get_repo(full_name)
    except NotFound:
        readable = False  # `info` stays what the caller knew, if anything
    except GitHubUnavailable:
        if row is not None and not live:
            return _result(row, listings)  # an old answer beats none
        raise
    try:
        chain, ancestor = _walk(info, listings, gateway)
    except GitHubUnavailable:
        if row is not None and not live:
            return _result(row, listings)
        raise

    name = info.full_name if info else full_name
    members = _members(chain, name, listings)
    values = {
        "full_name": name,
        "ancestor": ancestor,
        "memberships": [{"project": m.project, "role": m.role} for m in members],
        "chain": chain,
        "private": info.private if info else False,
        "fork": info.fork if info else False,
        "parent": (info.parent or "") if info else "",
        "readable": readable,
        "resolved_at": clock.now(),
    }
    if row is None:
        row = KnownRepo.objects.create(**values)
    else:
        for field, value in values.items():
            setattr(row, field, value)
        row.save()
    return _result(row, listings)


def is_through_ancestor(member: Member, repo: str) -> bool:
    """Whether `repo` counts as the project's only through an ancestor (it is a fork)."""
    return not same_repo(member.counts_as, repo)
