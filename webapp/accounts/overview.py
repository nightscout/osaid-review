"""Who may start tests, as the admin shows it: for each project, the rule GitHub answers and what
an administrator has granted by hand, side by side. Plain data out; the templates escape it."""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from registry import describe

from . import grants


@dataclass(frozen=True)
class GroupLine:
    """A group in a list shown inline: `lead` joins it to the one before, so a template needs no
    counter."""

    group: Group
    members: int = 0
    lead: str = ""


def _listed(groups, counted: bool) -> tuple[GroupLine, ...]:
    return tuple(
        GroupLine(group, group.user_set.count() if counted else 0, ", " if index else "")
        for index, group in enumerate(groups)
    )


@dataclass(frozen=True)
class ProjectLine:
    """One project on the admin's index."""

    key: str
    name: str
    rules: tuple  # registry.describe.RuleWords
    groups: tuple[GroupLine, ...]
    direct: int  # people who hold the permission themselves, in no group
    missing: bool  # the permission has no row yet: migrate, or sync_access_groups


def _visible_projects():
    """The projects the person looking may see: none whose repository they cannot read on
    GitHub (accounts.repo_access), staff or not."""
    from . import repo_access

    return repo_access.current().visible_projects()


def projects(viewer) -> list[ProjectLine]:
    """Every project, for a viewer who may see users or groups; nothing for one who may not."""
    if not (viewer.has_perm("auth.view_group") or viewer.has_perm("auth.view_user")):
        return []
    users = get_user_model().objects
    lines = []
    for project in _visible_projects():
        perm = grants.permission(project.key)
        found = Group.objects.filter(permissions=perm).order_by("name") if perm else []
        lines.append(
            ProjectLine(
                key=project.key,
                name=project.name,
                rules=describe.rule_words(project),
                groups=_listed(found, counted=True),
                direct=users.filter(user_permissions=perm).count() if perm else 0,
                missing=perm is None,
            )
        )
    return lines


@dataclass(frozen=True)
class PersonLine:
    """One project on a person's admin page."""

    key: str
    name: str
    rules: tuple
    grant: grants.Grant | None
    groups: tuple[GroupLine, ...]  # the person's groups that carry it, to link to
    # Filled in only by the page that asks GitHub (`github` is an accounts.access.Decision)
    github: object = None


def person(user, github: dict | None = None) -> list[PersonLine]:
    """Every project for one person: what an administrator granted them, and, when `github` is
    given (project key -> Decision), what GitHub's rules say."""
    held = grants.grants_for(user)
    lines = []
    for project in _visible_projects():
        grant = held.get(project.key)
        mine = user.groups.filter(name__in=grant.groups).order_by("name") if grant else ()
        lines.append(
            PersonLine(
                key=project.key,
                name=project.name,
                rules=describe.rule_words(project),
                grant=grant,
                groups=_listed(mine, counted=False),
                github=(github or {}).get(project.key),
            )
        )
    return lines
