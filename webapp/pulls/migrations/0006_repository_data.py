"""Repositories become rows of their own (step 2 of 3): one Repository for every repository name
the old tables hold (pull requests, the projects' lists, fork resolution's facts and the sync
bookkeeping), names that differ only in case being one repository. Fork resolution's facts and
the sync bookkeeping move onto it, and the projects' lists and the pull requests point at it.

GitHub's numeric ids are not known yet: each repository learns its id the next time GitHub
describes it. Two names of one renamed repository stay two rows until then (pulls.repositories
merges them when GitHub says they are one).

Backwards there is nothing to do here: 0007 puts the names, the facts and the bookkeeping back
in the old columns and tables, and 0005 drops the new ones."""

from django.db import migrations
from django.db.models import F

FACTS = ("ancestor", "memberships", "chain", "private", "fork", "parent", "readable")
SYNC = ("etag", "fetched_at", "last_error_at", "refreshed_at")


def _names(*lists) -> dict[str, str]:
    """Lower-case name to the spelling kept: the first met, the lists being in order of trust."""
    names: dict[str, str] = {}
    for found in lists:
        for name in found:
            if name:
                names.setdefault(name.lower(), name)
    return names


def make_repositories(apps, schema_editor):
    Repository = apps.get_model("pulls", "Repository")
    PullRequest = apps.get_model("pulls", "PullRequest")
    ProjectRepo = apps.get_model("pulls", "ProjectRepo")
    KnownRepo = apps.get_model("pulls", "KnownRepo")
    RepoSync = apps.get_model("pulls", "RepoSync")
    TestRun = apps.get_model("runs", "TestRun")
    AuditEvent = apps.get_model("runs", "AuditEvent")

    # GitHub's own spelling first: fork resolution's (a repository read), then the pull requests'
    # (GitHub's lists), then the sync's and the projects' (as the config and .gitmodules say)
    names = _names(
        KnownRepo.objects.order_by("-resolved_at", "id").values_list("full_name", flat=True),
        PullRequest.objects.order_by("id").values_list("repo", flat=True),
        RepoSync.objects.order_by("id").values_list("repo", flat=True),
        ProjectRepo.objects.order_by("id").values_list("repo", flat=True),
    )
    rows = {key: Repository(full_name=name) for key, name in names.items()}

    # Of several rows for one repository (names in different cases), the latest wins
    for known in KnownRepo.objects.order_by("resolved_at", "id"):
        row = rows[known.full_name.lower()]
        for field in FACTS:
            setattr(row, field, getattr(known, field))
        row.resolved_at = known.resolved_at
    for sync in RepoSync.objects.order_by(F("fetched_at").asc(nulls_first=True), "id"):
        row = rows[sync.repo.lower()]
        for field in SYNC:
            setattr(row, field, getattr(sync, field))
    for row in rows.values():
        row.save()

    seen: set[tuple[str, int]] = set()
    for listed in ProjectRepo.objects.order_by("id"):
        repository = rows[listed.repo.lower()]
        if (listed.project, repository.pk) in seen:  # the same repository in another case
            listed.delete()
            continue
        seen.add((listed.project, repository.pk))
        ProjectRepo.objects.filter(pk=listed.pk).update(repository=repository)

    # One pull request per repository and number: one saved twice under names that differ in
    # case is kept once (the first saved), with the runs and audit events of both
    kept: dict[tuple[int, int], int] = {}
    for pull in PullRequest.objects.order_by("id").only("id", "repo", "number"):
        repository = rows[pull.repo.lower()]
        key = (repository.pk, pull.number)
        if key in kept:
            TestRun.objects.filter(pull_id=pull.pk).update(pull_id=kept[key])
            AuditEvent.objects.filter(pull_id=pull.pk).update(pull_id=kept[key])
            PullRequest.objects.filter(pk=pull.pk).delete()
            continue
        kept[key] = pull.pk
        PullRequest.objects.filter(pk=pull.pk).update(repository=repository)


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0005_repository"),
        ("runs", "0003_auditevent_pull"),
    ]

    operations = [migrations.RunPython(make_repositories, migrations.RunPython.noop)]
