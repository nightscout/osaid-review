"""Repositories become rows of their own (step 1 of 3): the Repository and RepositoryName tables,
and the foreign keys to them, empty for now. 0006 fills them; 0007 drops what they replace."""

import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0004_refresh_cooldown"),
    ]

    operations = [
        migrations.CreateModel(
            name="Repository",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("github_id", models.BigIntegerField(blank=True, null=True, unique=True)),
                ("full_name", models.CharField(max_length=200)),
                ("ancestor", models.CharField(blank=True, default="", max_length=200)),
                ("memberships", models.JSONField(default=list)),
                ("chain", models.JSONField(default=list)),
                ("private", models.BooleanField(default=False)),
                ("fork", models.BooleanField(default=False)),
                ("parent", models.CharField(blank=True, default="", max_length=200)),
                ("readable", models.BooleanField(default=True)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("etag", models.CharField(blank=True, default="", max_length=200)),
                ("fetched_at", models.DateTimeField(blank=True, null=True)),
                ("last_error_at", models.DateTimeField(blank=True, null=True)),
                ("refreshed_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("full_name"),
                        name="repository_full_name_unique",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="RepositoryName",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("left_at", models.DateTimeField()),
                (
                    "repository",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="names",
                        to="pulls.repository",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        name="repositoryname_name_unique",
                    )
                ],
            },
        ),
        migrations.AddField(
            model_name="projectrepo",
            name="repository",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="project_repos",
                to="pulls.repository",
            ),
        ),
        migrations.AddField(
            model_name="pullrequest",
            name="repository",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pulls",
                to="pulls.repository",
            ),
        ),
    ]
