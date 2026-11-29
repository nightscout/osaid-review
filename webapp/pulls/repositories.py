"""From a repository's name to its row, and keeping the rows true to what GitHub says.

Everywhere else a repository is a name ("owner/name"), as the config, `.gitmodules`, addresses
and GitHub's answers give it. Here a name becomes the `Repository` row: the row whose name it is
now (compared without regard to case), else the row that had it before a rename or a transfer
(`RepositoryName`).

`learn` is the one place that writes what GitHub said a repository is: its numeric id and its
name now, and the name it was asked by. A known id under a new name renames the row (the old name
is kept, so old links still find it); rows that turn out to be one repository are merged into
one (pull requests, runs, the projects' lists and all); two rows never hold one id. Nothing here
asks GitHub anything: it only records what other reads brought back.
"""

from collections.abc import Iterable

from django.db import IntegrityError, transaction
from django.db.models.functions import Lower

from . import clock
from .models import ProjectRepo, PullRequest, Repository, RepositoryName

# What a row whose name GitHub has given to another repository is called until GitHub says
# where it went: its name with this and its id after it. GitHub names never hold it, so it is
# never confused with one, and no address leads to it.
PARKED = "~"


def named(name: str) -> Repository | None:
    """The row of the repository called `name` now, else the one that was called that last."""
    if not name:
        return None
    row = Repository.objects.filter(full_name__iexact=name).first()
    if row is not None:
        return row
    old = RepositoryName.objects.filter(name__iexact=name).select_related("repository").first()
    return old.repository if old is not None else None


def named_many(names: Iterable[str]) -> dict[str, Repository]:
    """`named` for many names at once (two queries at most). Key: each name found, lower-cased;
    a name with no row is left out."""
    wanted = {name.lower() for name in names if name}
    if not wanted:
        return {}
    rows = {
        row.full_name.lower(): row
        for row in Repository.objects.annotate(lowered=Lower("full_name")).filter(
            lowered__in=wanted
        )
    }
    missing = wanted - rows.keys()
    if missing:
        former = (
            RepositoryName.objects.annotate(lowered=Lower("name"))
            .filter(lowered__in=missing)
            .select_related("repository")
        )
        rows.update((old.name.lower(), old.repository) for old in former)
    return rows


def for_name(name: str) -> Repository:
    """The row for `name`, made (with no id yet) when there is none."""
    row = named(name)
    if row is not None:
        return row
    try:
        with transaction.atomic():
            return Repository.objects.create(full_name=name)
    except IntegrityError:  # made meanwhile by another request
        return Repository.objects.get(full_name__iexact=name)


def for_names(names: Iterable[str]) -> dict[str, Repository]:
    """`for_name` for many names. Key: each name, lower-cased."""
    names = list(names)
    rows = named_many(names)
    for name in names:
        if name and name.lower() not in rows:
            rows[name.lower()] = for_name(name)
    return rows


def saved_pull(name: str, number: int) -> PullRequest | None:
    """The saved pull request `number` of the repository called `name` (now or before)."""
    row = named(name)
    if row is None:
        return None
    pr = PullRequest.objects.filter(repository=row, number=number).first()
    if pr is not None:
        pr.repository = row
    return pr


def aliases() -> dict[str, tuple[str, ...]]:
    """Every name of each repository that has had more than one: lower-cased name to (the name
    now, then the names it had, latest first). One query; empty when nothing was ever renamed."""
    found: dict[int, list[str]] = {}
    former = RepositoryName.objects.select_related("repository").order_by("-left_at", "-id")
    for old in former:
        found.setdefault(old.repository_id, [old.repository.full_name]).append(old.name)
    return {name.lower(): tuple(names) for names in found.values() for name in names}


# ---------------------------------------------------------------- what GitHub said


def learn(full_name: str, github_id: int | None = None, *, asked: str = "") -> Repository:
    """The row of the repository GitHub just described as `full_name` (in GitHub's case) with
    `github_id` (None when GitHub did not say), having been asked about it as `asked` (a name it
    may have had: GitHub answers an old name with the repository under its new one).

    The row is the one holding the id, else the one called `full_name`, else the one `asked`
    names; any other of those that is the same repository (no id, or the same id) is merged into
    it. It takes the id if it had none, and `full_name`, keeping the name it had and `asked` as
    former names. When GitHub gave the id, a row with another id that is called `full_name` or
    `asked` lost that name on GitHub: it is parked until GitHub names it again."""
    try:
        return _learn(full_name, github_id, asked)
    except IntegrityError:  # a row made meanwhile by another request: look again
        return _learn(full_name, github_id, asked)


def _learn(full_name: str, github_id: int | None, asked: str) -> Repository:
    asked = asked if asked and asked.lower() != full_name.lower() else ""
    with transaction.atomic():
        found = [
            Repository.objects.filter(github_id=github_id).first() if github_id else None,
            Repository.objects.filter(full_name__iexact=full_name).first(),
            named(asked) if asked else None,
        ]
        held = {full_name.lower(), asked.lower()} - {""}
        target: Repository | None = None
        known = github_id
        seen: set[int] = set()
        for row in found:
            if row is None or row.pk in seen:
                continue
            seen.add(row.pk)
            if known is not None and row.github_id not in (None, known):
                if github_id is not None and row.full_name.lower() in held:
                    _park(row)
                continue
            known = known or row.github_id
            if target is None:
                target = row
            else:
                _merge(row, into=target)
        if target is None:
            target = Repository.objects.create(full_name=full_name, github_id=known)
        else:
            changed = []
            if known is not None and target.github_id is None:
                target.github_id = known
                changed.append("github_id")
            if target.full_name != full_name:
                was = target.full_name
                if was.lower() != full_name.lower() and PARKED not in was:
                    _leave(was, target)
                target.full_name = full_name
                changed.append("full_name")
            if changed:
                target.save(update_fields=changed)
        _claim(full_name)
        if asked:
            _leave(asked, target)
    return target


def _claim(name: str) -> None:
    """A repository is called `name` now: it is no longer anyone's former name."""
    RepositoryName.objects.filter(name__iexact=name).delete()


def _leave(name: str, row: Repository) -> None:
    """`name` is a name `row` had: it finds `row` from now on (whoever had it before), unless
    another row is called that now."""
    if Repository.objects.filter(full_name__iexact=name).exclude(pk=row.pk).exists():
        return
    RepositoryName.objects.filter(name__iexact=name).delete()
    RepositoryName.objects.create(repository=row, name=name, left_at=clock.now())


def _park(row: Repository) -> None:
    row.full_name = f"{row.full_name}{PARKED}{row.github_id}"
    row.save(update_fields=["full_name"])


def _merge(loser: Repository, *, into: Repository) -> None:
    """Make one row of two that are the same repository: `loser`'s pull requests, projects'
    lists, names, facts and sync state go to `into`, and `loser` goes. A pull request both rows
    have is kept once (`into`'s), with every run and audit event of either."""
    target = into
    for pull in PullRequest.objects.filter(repository=loser):
        twin = PullRequest.objects.filter(repository=target, number=pull.number).first()
        if twin is None:
            PullRequest.objects.filter(pk=pull.pk).update(repository=target)
            continue
        for relation in PullRequest._meta.related_objects:  # runs, audit events
            field = relation.field.name
            relation.related_model.objects.filter(**{field: pull}).update(**{field: twin})
        pull.delete()
    projects = set(ProjectRepo.objects.filter(repository=target).values_list("project", flat=True))
    for listed in ProjectRepo.objects.filter(repository=loser):
        if listed.project in projects:
            listed.delete()
        else:
            ProjectRepo.objects.filter(pk=listed.pk).update(repository=target)
    changed: list[str] = []
    if loser.resolved_at and (target.resolved_at is None or loser.resolved_at > target.resolved_at):
        for field in Repository.FACTS:
            setattr(target, field, getattr(loser, field))
        changed += Repository.FACTS
    if target.fetched_at is None and loser.fetched_at is not None:
        for field in ("etag", "fetched_at", "last_error_at"):
            setattr(target, field, getattr(loser, field))
        changed += ["etag", "fetched_at", "last_error_at"]
    if loser.refreshed_at and (
        target.refreshed_at is None or loser.refreshed_at > target.refreshed_at
    ):
        target.refreshed_at = loser.refreshed_at
        changed.append("refreshed_at")
    RepositoryName.objects.filter(repository=loser).update(repository=target)
    name = loser.full_name
    loser.delete()
    if changed:
        target.save(update_fields=changed)
    if name.lower() != target.full_name.lower() and PARKED not in name:
        _leave(name, target)
