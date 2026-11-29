"""Repositories become rows of their own (step 3 of 3): the projects' lists and the pull requests
are keyed by their repository, and the name columns and the tables Repository replaces go.

Backwards, the old tables and columns come back first, then the names, the facts and the
bookkeeping are copied back into them (`restore`), and only then are the old unique constraints
put back, so they hold over real names."""

import django.db.models.deletion
from django.db import migrations, models

FACTS = ("ancestor", "memberships", "chain", "private", "fork", "parent", "readable")
SYNC = ("etag", "fetched_at", "last_error_at", "refreshed_at")


def restore(apps, schema_editor):
    Repository = apps.get_model("pulls", "Repository")
    PullRequest = apps.get_model("pulls", "PullRequest")
    ProjectRepo = apps.get_model("pulls", "ProjectRepo")
    KnownRepo = apps.get_model("pulls", "KnownRepo")
    RepoSync = apps.get_model("pulls", "RepoSync")

    for row in Repository.objects.all():
        PullRequest.objects.filter(repository=row).update(repo=row.full_name)
        ProjectRepo.objects.filter(repository=row).update(repo=row.full_name)
        if row.resolved_at is not None:
            KnownRepo.objects.create(
                full_name=row.full_name,
                resolved_at=row.resolved_at,
                **{field: getattr(row, field) for field in FACTS},
            )
        if row.fetched_at or row.etag or row.last_error_at or row.refreshed_at:
            RepoSync.objects.create(
                repo=row.full_name, **{field: getattr(row, field) for field in SYNC}
            )


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0006_repository_data"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="projectrepo", name="projectrepo_unique"),
        migrations.RemoveConstraint(model_name="pullrequest", name="pullrequest_unique"),
        # So that, backwards, the columns come back over existing rows
        migrations.AlterField(
            model_name="projectrepo",
            name="repo",
            field=models.CharField(default="", max_length=200),
        ),
        migrations.AlterField(
            model_name="pullrequest",
            name="repo",
            field=models.CharField(default="", max_length=200),
        ),
        migrations.RunPython(migrations.RunPython.noop, restore),
        migrations.RemoveField(model_name="projectrepo", name="repo"),
        migrations.RemoveField(model_name="pullrequest", name="repo"),
        migrations.AlterField(
            model_name="projectrepo",
            name="repository",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="project_repos",
                to="pulls.repository",
            ),
        ),
        migrations.AlterField(
            model_name="pullrequest",
            name="repository",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pulls",
                to="pulls.repository",
            ),
        ),
        migrations.AddConstraint(
            model_name="projectrepo",
            constraint=models.UniqueConstraint(
                fields=("project", "repository"), name="projectrepo_unique"
            ),
        ),
        migrations.AddConstraint(
            model_name="pullrequest",
            constraint=models.UniqueConstraint(
                fields=("repository", "number"), name="pullrequest_unique"
            ),
        ),
        migrations.DeleteModel(name="KnownRepo"),
        migrations.DeleteModel(name="RepoSync"),
    ]
