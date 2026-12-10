"""Access an administrator grants by hand, in the admin, beside the rules GitHub answers.

Every project has one permission, "Can start <Project> tests" (`start_<project key>`, on
accounts.ProjectAccess). A person who holds it, through any of their groups or directly, is
allowed in that project exactly as if they had passed one of its access rules in projects.toml:
the same sign-in, the same tests, autofills and agentic reviews, the same limits. Nothing else
grants access by hand, and a superuser holds it only if it was granted like anyone else's.

Every project also gets a group that carries its permission, "<Project> testers", made by `sync`
after every migrate (and by `manage.py sync_access_groups`). A group may be renamed, and others
may carry the permission too: `sync` makes the group only while no group carries it.

This module says what is granted. accounts.access is the one place that decides with it.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType

from registry import get_registry
from registry.model import Project

from .models import ProjectAccess

PREFIX = "start_"


def codename(project_key: str) -> str:
    return f"{PREFIX}{project_key}"


def permission_name(project: Project) -> str:
    return f"Can start {project.name} tests"


def group_name(project: Project) -> str:
    return f"{project.name} testers"


def content_type() -> ContentType:
    return ContentType.objects.get_for_model(ProjectAccess)


def permissions():
    """Every project permission there is a row for, a removed project's included."""
    return Permission.objects.filter(content_type=content_type(), codename__startswith=PREFIX)


def permission(project_key: str) -> Permission | None:
    return permissions().filter(codename=codename(project_key)).first()


@dataclass(frozen=True)
class Grant:
    """How a person holds one project's permission: through these groups of theirs (by name, in
    order), directly, or both."""

    project_key: str
    groups: tuple[str, ...] = ()
    direct: bool = False


def _collect(direct: Iterable[str], through: Iterable[tuple[str, str]]) -> dict[str, Grant]:
    known = set(get_registry().project_keys)
    groups: dict[str, list[str]] = {}
    for code, group in through:
        groups.setdefault(code[len(PREFIX) :], []).append(group)
    held = {code[len(PREFIX) :] for code in direct}
    return {
        key: Grant(key, tuple(sorted(groups.get(key, ()))), key in held)
        for key in sorted(held | set(groups))
        if key in known
    }


def grants_for(user) -> dict[str, Grant]:
    """What the person was granted by hand, by project key, read from the database now (two
    queries). Nothing for someone who is not a saved, active user, and nothing for a project the
    configuration no longer has."""
    if getattr(user, "pk", None) is None or not getattr(user, "is_active", False):
        return {}
    ours = {"content_type": content_type(), "codename__startswith": PREFIX}
    direct = Permission.objects.filter(user=user, **ours).values_list("codename", flat=True)
    through = Group.objects.filter(
        user=user,
        permissions__content_type=ours["content_type"],
        permissions__codename__startswith=PREFIX,
    ).values_list("permissions__codename", "name")
    return _collect(direct, through)


def grants_from_prefetch(user) -> dict[str, Grant]:
    """The same answer for a user whose `user_permissions` and `groups__permissions` were
    prefetched (a list of people), with no query of its own."""
    if not user.is_active:
        return {}
    ours = content_type().pk

    def mine(perm: Permission) -> bool:
        return perm.content_type_id == ours and perm.codename.startswith(PREFIX)

    direct = [perm.codename for perm in user.user_permissions.all() if mine(perm)]
    through = [
        (perm.codename, group.name)
        for group in user.groups.all()
        for perm in group.permissions.all()
        if mine(perm)
    ]
    return _collect(direct, through)


def sync() -> list[str]:
    """Make each project's permission, and a group that carries it when no group does. Returns
    what it made, in words. Safe to run any number of times; it takes nothing away, so the
    permission of a project that left the configuration stays (and grants nothing)."""
    made: list[str] = []
    kind = content_type()
    for project in get_registry().projects:
        perm, created = Permission.objects.update_or_create(
            content_type=kind,
            codename=codename(project.key),
            defaults={"name": permission_name(project)},
        )
        if created:
            made.append(f'the permission "{perm.name}"')
        if not Group.objects.filter(permissions=perm).exists():
            group, created = Group.objects.get_or_create(name=group_name(project))
            group.permissions.add(perm)
            made.append(
                f'the group "{group.name}"' if created else f'"{perm.name}" on "{group.name}"'
            )
    return made
