"""The signed-in person's tabs, read for a page and saved after a change, and the repositories a
group can be made of."""

from dataclasses import dataclass

from django.db import transaction
from django.http import HttpRequest

from accounts.access import project_decisions
from github import GitHubUnavailable
from osaid_review import timing
from registry import get_registry

from .layout import GROUP_PREFIX, Layout, RepoRule, group_id, resolve
from .models import ProjectChoiceForYours, TabRepos, TabSettings

# A TabRepos row for a project as Your projects alone lists it
YOURS_PREFIX = "yours:"
CACHE_ATTRIBUTE = "_tab_layout"
CHOICES_ATTRIBUTE = "_tab_repo_choices"


@dataclass(frozen=True)
class RepoChoice:
    name: str  # "owner/name", as the project lists it now
    projects: str  # the names of the projects that list it, for the picker to show


@dataclass(frozen=True)
class ProjectChoice:
    key: str
    name: str
    repos: tuple[str, ...]  # the repositories it brings into a group now

    @property
    def repo_count(self) -> int:
        return len(self.repos)


@dataclass(frozen=True)
class GroupChoices:
    """What the group forms offer: every project, with how many repositories it brings in, and
    every repository of any project, to pick one by one."""

    projects: tuple[ProjectChoice, ...]
    repos: tuple[RepoChoice, ...]

    @property
    def repo_names(self) -> list[str]:
        return [r.name for r in self.repos]


def _person(request: HttpRequest):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    return user


def visible_registry(request: HttpRequest | None):
    """The registry as the person may see it: no tab, group choice or project for a project
    whose repository they cannot read on GitHub (accounts.repo_access)."""
    from accounts import repo_access

    return repo_access.for_request(request).registry() if request is not None else get_registry()


def involved(request: HttpRequest) -> set[str] | None:
    """The keys of the projects the person is part of, as the session knows it; None when GitHub
    cannot be asked just now."""
    try:
        decisions = project_decisions(request)
    except GitHubUnavailable:
        return None
    return {key for key, decision in decisions.items() if decision.involved}


def layout_for(request: HttpRequest) -> Layout:
    """The tabs this request's person sees, worked out once per request."""
    cached = getattr(request, CACHE_ATTRIBUTE, None)
    if cached is not None:
        return cached
    registry = visible_registry(request)
    person = _person(request)
    if person is None:
        layout = resolve(registry, nobody=True)
    else:
        row = TabSettings.objects.filter(user=person).only("layout").first()
        layout = resolve(registry, row.layout if row else None, involved(request))
    setattr(request, CACHE_ATTRIBUTE, layout)
    return layout


def save(request: HttpRequest, data: dict) -> None:
    person = _person(request)
    if person is None:
        return
    TabSettings.objects.update_or_create(user=person, defaults={"layout": data})
    # a deleted group takes its choice of repositories with it
    kept = [group_id(g["number"]) for g in data.get("groups", [])]
    _group_rules(person).exclude(tab__in=kept).delete()
    if hasattr(request, CACHE_ATTRIBUTE):
        delattr(request, CACHE_ATTRIBUTE)


def reset(request: HttpRequest) -> None:
    """Back to the tabs everyone starts with."""
    person = _person(request)
    if person is not None:
        TabSettings.objects.filter(user=person).delete()
        _group_rules(person).delete()  # group numbers start again from 1
    if hasattr(request, CACHE_ATTRIBUTE):
        delattr(request, CACHE_ATTRIBUTE)


def _group_rules(user):
    return TabRepos.objects.filter(user=user, tab__startswith=GROUP_PREFIX)


def repo_rules(user) -> dict[str, RepoRule]:
    """The person's changes to the repositories of their tabs: project key or "g:<number>" to
    RepoRule. A tab not named lists its usual ones."""
    if user is None or not user.is_authenticated:
        return {}
    rows = TabRepos.objects.filter(user=user).values_list("tab", "mode", "repos")
    read = {tab: RepoRule.read(mode, repos) for tab, mode, repos in rows}
    return {tab: rule for tab, rule in read.items() if rule}


def yours_repo_overrides(user) -> dict[str, RepoRule]:
    """What the person chose for projects in Your projects alone: project key to RepoRule. A
    project not named lists there what its tab does."""
    rules = repo_rules(user).items()
    return {tab[len(YOURS_PREFIX) :]: r for tab, r in rules if tab.startswith(YOURS_PREFIX)}


def yours_repo_rules(user) -> dict[str, RepoRule]:
    """What each project lists in the person's Your projects (pulls.listing.adjusted_each)."""
    return {**repo_rules(user), **yours_repo_overrides(user)}


def reset_yours_repos(user) -> None:
    """Every project's repositories in Your projects back to what its tab lists."""
    TabRepos.objects.filter(user=user, tab__startswith=YOURS_PREFIX).delete()


def save_repo_rule(user, tab: str, rule: RepoRule | None) -> None:
    """Keep the person's choice for one tab (None: back to its usual repositories)."""
    if rule is None:
        TabRepos.objects.filter(user=user, tab=tab).delete()
    else:
        TabRepos.objects.update_or_create(
            user=user, tab=tab, defaults={"mode": rule.mode, "repos": list(rule.repos)}
        )


def usual_repos(
    request: HttpRequest, projects: tuple[str, ...], repos: tuple[str, ...] = ()
) -> list[str]:
    """The repositories of the projects `projects` (keys) and the single ones `repos` as they
    are listed to the person before any change of their own, by their names now."""
    from pulls import listing
    from pulls.membership import listings_for

    listings = listings_for(request, get_registry())
    found = [p for p in listings.registry.projects if p.key in projects]
    only = None
    if repos:
        found, only = listing.with_repos(found, listings, repos)
    return listing.shown_repos(found, listings, listing.Filters(), only)


def yours_choices(user) -> dict[str, bool]:
    """The person's say on their Your projects: project key to True (always in it) or False
    (left out). A project not named is automatic."""
    if user is None or not user.is_authenticated:
        return {}
    rows = ProjectChoiceForYours.objects.filter(user=user)
    return dict(rows.values_list("project", "included"))


def save_yours_choices(user, choices: dict[str, bool | None]) -> None:
    """Keep each named project's choice (None: back to automatic). Others are left as they are."""
    with transaction.atomic():
        for key, included in choices.items():
            if included is None:
                ProjectChoiceForYours.objects.filter(user=user, project=key).delete()
            else:
                ProjectChoiceForYours.objects.update_or_create(
                    user=user, project=key, defaults={"included": included}
                )


def reset_yours_choices(user) -> None:
    """Every project back to automatic."""
    ProjectChoiceForYours.objects.filter(user=user).delete()


@timing.timed("group_choices")
def group_choices(request: HttpRequest | None = None) -> GroupChoices:
    """The projects and repositories the group forms offer, from the config and what discovery
    last saved (never GitHub), worked out once per request."""
    cached = getattr(request, CHOICES_ATTRIBUTE, None) if request is not None else None
    if cached is not None:
        return cached
    # pulls lists the repositories; it imports hometabs, so it is imported here
    from pulls.listing import repos_of
    from pulls.membership import listings_for

    registry = visible_registry(request)
    listings = listings_for(request, get_registry())
    names: dict[str, str] = {}
    listed_by: dict[str, list[str]] = {}
    projects = []
    for project in registry.projects:
        entries = repos_of(project, listings)
        repos = tuple(sorted((e.repo for e in entries), key=str.lower))
        projects.append(ProjectChoice(project.key, project.name, repos))
        for entry in entries:
            key = entry.repo.lower()
            names.setdefault(key, entry.repo)
            listed_by.setdefault(key, []).append(project.name)
    repos = tuple(
        RepoChoice(names[key], ", ".join(listed_by[key])) for key in sorted(names, key=str.lower)
    )
    choices = GroupChoices(tuple(projects), repos)
    if request is not None:
        setattr(request, CHOICES_ATTRIBUTE, choices)
    return choices
