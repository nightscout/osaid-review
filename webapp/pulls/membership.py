"""Which projects a repository belongs to, and in which role. One function, `resolve`.

A repository belongs to every project that lists it, in the role it is listed with. One that no
project lists belongs through its nearest ancestor (its parent, then that one's parent, at most
three steps) that some project lists, in the ancestor's role, to the projects that have
`forks = true`. The nearest listed ancestor wins, not the root of the fork network. What GitHub
said about the repository and its parents is saved, so the walk happens once, and it takes no
call at all when GitHub already named the parents (RepoInfo.parents, as the forks query does).
`could_belong` answers from those alone, so a person's forks that cannot belong to any project
are never looked up. A fork whose nearest listed ancestor's projects all take no forks belongs to
none; its pull requests may still be shown by their address (lookup.shown_by_address), which
nothing here saves.

A repository is listed under every name it has had: the config and `.gitmodules` may still name
a repository GitHub has since renamed or transferred, and the pull requests in it (saved under
its name now) belong all the same. What is saved is the repository's row (pulls.repositories),
found by any of its names.
"""

from dataclasses import dataclass, replace
from datetime import timedelta

from django.conf import settings

from github import GitHubUnavailable, NotFound, RepoInfo, get_gateway
from github.gateway import MAX_PARENTS, Gateway
from osaid_review import timing
from registry import get_registry
from registry.model import Registry, same_repo

from . import clock, discovery, repositories
from .models import Repository

MAX_STEPS = MAX_PARENTS  # 3


@dataclass(frozen=True)
class Member:
    project: str  # key
    role: str  # root | other
    # The project's repository it counts as, as the project names it: itself, or the ancestor
    counts_as: str
    # Every name of that repository when it has had more than one (it was renamed): a pull
    # request under any of them is in the repository itself, not in a fork of it
    names: tuple[str, ...] = ()
    # A fork in a project that takes no forks, opened by its address only because its owner may
    # use osaid-review (lookup.shown_by_address): shown, and nothing is offered on it. Never
    # saved, and never given by `resolve`
    forks_off: bool = False


@dataclass(frozen=True)
class Resolution:
    repo: str  # in GitHub's case when it is known
    readable: bool  # False: private or not there, and osaid-review cannot tell which
    private: bool
    fork: bool
    parent: str
    members: tuple[Member, ...]
    # The nearest of its parents that some project lists, "" for none (or for one it is not
    # through, because a project lists the repository itself)
    ancestor: str = ""

    @property
    def project_keys(self) -> tuple[str, ...]:
        return tuple(m.project for m in self.members)

    @property
    def forks_off(self) -> bool:
        """Whether it is only shown: a fork opened by its address in projects that take no
        forks (Member.forks_off), where nothing is offered."""
        return bool(self.members) and all(m.forks_off for m in self.members)

    def member(self, project_key: str) -> Member | None:
        return next((m for m in self.members if m.project == project_key), None)


class Listings:
    """Which projects list which repository, from the config and what discovery found.
    `aliases` gives every name of each repository that has had more than one (lower-cased name to
    the name now, then the names before), so that a repository is listed by any of them."""

    def __init__(
        self,
        registry: Registry,
        discovered: dict[str, tuple[str, ...]],
        aliases: dict[str, tuple[str, ...]] | None = None,
        branches: dict[str, dict[str, tuple[str, ...]]] | None = None,
    ) -> None:
        self.registry = registry
        self.discovered = discovered
        self.aliases = aliases or {}
        # project key -> discovered repository (name now, lower-cased) -> branches it follows
        self.branches = branches or {}
        # What one person may not see (accounts.repo_access), for the Listings a page shows them
        # (`listings_for`): repositories (any name they have had, lower-cased) and project keys.
        # Empty everywhere else: memberships are saved from the whole picture (`resolve`).
        self.hidden: frozenset[str] = frozenset()
        self.hidden_projects: frozenset[str] = frozenset()

    def hides(self, repo: str) -> bool:
        """Whether the person these Listings are for may not see `repo`."""
        if not self.hidden:
            return False
        return any(name.lower() in self.hidden for name in self.aliases.get(repo.lower(), (repo,)))

    @classmethod
    @timing.timed("listings_load")
    def load(cls, registry: Registry | None = None, gateway: Gateway | None = None):
        registry = registry or get_registry()
        return cls(
            registry,
            discovery.discovered_map(registry, gateway),
            repositories.aliases(),
            discovery.branches_map(registry),
        )

    def current(self, repo: str) -> str:
        """The repository's name now: `repo`, unless it is a name the repository had."""
        return self.aliases.get(repo.lower(), (repo,))[0]

    def listing(self, repo: str) -> list[Member]:
        """The projects that list `repo`, by any name it has had (each member counts as the
        name its project lists)."""
        names = self.aliases.get(repo.lower(), (repo,))
        if self.hides(repo):
            return []
        others = names if len(names) > 1 else ()
        members = []
        for project in self.registry.projects:
            if project.key in self.hidden_projects:
                continue
            discovered = self.discovered.get(project.key, ())
            for name in names:
                role = project.role_of(name, discovered=discovered)
                if role is not None:
                    members.append(Member(project.key, role, name, others))
                    break
        return members

    def through(self, ancestor: str) -> list[Member]:
        """The members a fork of `ancestor` would be: those projects that list it and take
        forks."""
        return [m for m in self.listing(ancestor) if self.registry.project(m.project).forks]

    @property
    def any_take_forks(self) -> bool:
        return any(project.forks for project in self.registry.projects)


LISTINGS_ATTRIBUTE = "_listings"


def listings_for(request, registry: Registry | None = None, gateway: Gateway | None = None):
    """The Listings as the person behind the request may see them, loaded once per request: a
    list page and the tab bar's group forms (hometabs.store.group_choices) both read them. A
    repository or project they may not see (accounts.repo_access) is in none of them. Never
    pass these to `resolve`, which saves what it finds for everyone."""
    cached = getattr(request, LISTINGS_ATTRIBUTE, None) if request is not None else None
    if cached is not None:
        return cached
    listings = Listings.load(registry, gateway)
    if request is not None:
        from accounts import repo_access

        viewer = repo_access.for_request(request)
        listings.hidden = viewer.hidden_names()
        listings.hidden_projects = viewer.hidden_projects()
        setattr(request, LISTINGS_ATTRIBUTE, listings)
    return listings


def _nearest(chain: list[str], repo: str, listings: Listings) -> str:
    """The nearest ancestor in `chain` that a project lists, "" when there is none or a project
    lists `repo` itself."""
    if listings.listing(repo):
        return ""
    return next((ancestor for ancestor in chain if listings.listing(ancestor)), "")


def _members(chain: list[str], repo: str, listings: Listings) -> list[Member]:
    own = listings.listing(repo)
    if own:
        return own
    ancestor = _nearest(chain, repo, listings)
    # the nearest one decides, even if it gives none
    return listings.through(ancestor) if ancestor else []


def _known_parents(info: RepoInfo | None) -> tuple[str, ...] | None:
    """The parents GitHub named along with the repository, if it did and they start at its
    parent."""
    if info is None or info.parents is None:
        return None
    parents = tuple(info.parents)
    if (parents[0] if parents else None) != info.parent:
        return None
    return parents


def _walk(info: RepoInfo | None, listings: Listings, gateway: Gateway) -> tuple[list[str], str]:
    """The parents of a repository, nearest first, stopping at the first that a project lists.
    Returns (chain, nearest listed ancestor or ""). Parents GitHub already named are not asked
    for again."""
    chain: list[str] = []
    known = _known_parents(info)
    if known is not None:
        for parent in known[:MAX_STEPS]:
            chain.append(parent)
            if listings.listing(parent):
                return chain, parent
        return chain, ""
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


def could_belong(info: RepoInfo, listings: Listings) -> bool:
    """Whether a repository can belong to a project, from what GitHub said with it and no call:
    a project lists it; or some project takes forks and it is a fork whose parents, where GitHub
    named them, lead to a listed ancestor that gives a membership. Unnamed parents: it can."""
    if listings.listing(info.full_name):
        return True
    if not info.parent or not listings.any_take_forks:
        return False
    known = _known_parents(info)
    if known is None:
        return True
    for parent in known[:MAX_STEPS]:
        if listings.listing(parent):
            return bool(listings.through(parent))  # the nearest one decides
    return False


def _is_fresh(row: Repository) -> bool:
    if row.resolved_at is None:
        return False
    seconds = (
        settings.PULLS_KNOWN_REPO_SECONDS
        if row.readable
        else settings.PULLS_UNREADABLE_RECHECK_SECONDS
    )
    return clock.now() - row.resolved_at < timedelta(seconds=seconds)


def _result(row: Repository, listings: Listings) -> Resolution:
    chain = list(row.chain)
    members = _members(chain, row.full_name, listings)
    return Resolution(
        repo=row.full_name,
        readable=row.readable,
        private=row.private,
        fork=row.fork,
        parent=row.parent,
        members=tuple(members),
        ancestor=_nearest(chain, row.full_name, listings),
    )


def saved(full_name: str, listings: Listings) -> Resolution | None:
    """What was last worked out for `full_name`, however old, without asking GitHub. None when
    nothing is saved."""
    row = repositories.named(full_name)
    return _result(row, listings) if _resolved(row) else None


def _resolved(row: Repository | None) -> bool:
    return row is not None and row.resolved_at is not None


@timing.timed("repo_resolve")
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
    row = repositories.named(full_name)
    if row is not None and not live and _is_fresh(row):
        return _result(row, listings)

    readable = True
    info = known
    try:
        if known is None or known.private:
            info = gateway.get_repo(full_name)
            if _known_parents(known) is not None and info.parent == known.parent:
                info = replace(info, parents=known.parents)  # still true: not asked again
    except NotFound:
        readable = False  # `info` stays what the caller knew, if anything
    except GitHubUnavailable:
        if _resolved(row) and not live:
            return _result(row, listings)  # an old answer beats none
        raise
    try:
        chain, ancestor = _walk(info, listings, gateway)
    except GitHubUnavailable:
        if _resolved(row) and not live:
            return _result(row, listings)
        raise

    if info is not None:  # GitHub's name (it may have been renamed) and id
        row = repositories.learn(info.full_name, info.github_id, asked=full_name)
    elif row is None:
        row = repositories.for_name(full_name)
    members = _members(chain, row.full_name, listings)
    values = {
        "ancestor": ancestor,
        "memberships": [{"project": m.project, "role": m.role} for m in members],
        "chain": chain,
        "private": info.private if info else False,
        "fork": info.fork if info else False,
        "parent": (info.parent or "") if info else "",
        "readable": readable,
        "resolved_at": clock.now(),
    }
    for field, value in values.items():
        setattr(row, field, value)
    row.save(update_fields=list(values))
    return _result(row, listings)


def is_through_ancestor(member: Member, repo: str) -> bool:
    """Whether `repo` counts as the project's only through an ancestor (it is a fork)."""
    return not any(same_repo(name, repo) for name in (member.counts_as, *member.names))
