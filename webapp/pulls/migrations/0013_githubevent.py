import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0012_pullrequest_merge_unread"),
    ]

    operations = [
        migrations.CreateModel(
            name="GitHubEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("delivery", models.CharField(max_length=64, unique=True)),
                ("event", models.CharField(max_length=40)),
                ("action", models.CharField(blank=True, default="", max_length=40)),
                ("sha", models.CharField(blank=True, default="", max_length=64)),
                ("received_at", models.DateTimeField()),
                ("handled_at", models.DateTimeField(blank=True, null=True)),
                (
                    "repository",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="github_events",
                        to="pulls.repository",
                    ),
                ),
            ],
            options={"verbose_name": "GitHub event"},
        ),
    ]
