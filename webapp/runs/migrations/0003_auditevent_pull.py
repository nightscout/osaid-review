"""Audit events link to the pull request they are about. Existing events are linked where a saved
pull request has the same repository (compared without regard to case) and number; the others
keep only the repository and number they name."""

import django.db.models.deletion
from django.db import migrations, models


def link_events(apps, schema_editor):
    AuditEvent = apps.get_model("runs", "AuditEvent")
    PullRequest = apps.get_model("pulls", "PullRequest")
    saved = {
        (repo.lower(), number): pk
        for pk, repo, number in PullRequest.objects.order_by("-id").values_list(
            "id", "repo", "number"
        )
    }
    events = AuditEvent.objects.filter(pull__isnull=True, number__isnull=False).exclude(repo="")
    for event in events.only("id", "repo", "number"):
        pk = saved.get((event.repo.lower(), event.number))
        if pk is not None:
            AuditEvent.objects.filter(pk=event.pk).update(pull_id=pk)


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0004_refresh_cooldown"),
        ("runs", "0002_testrun_runner_key"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditevent",
            name="pull",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="audit_events",
                to="pulls.pullrequest",
            ),
        ),
        migrations.RunPython(link_events, migrations.RunPython.noop),
    ]
