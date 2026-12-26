from django.db import migrations, models


def forget_etags(apps, schema_editor):
    """An unchanged list ("not modified") would never bring the assignees of the pull requests
    already saved, so each repository is read whole once more."""
    apps.get_model("pulls", "Repository").objects.exclude(etag="").update(etag="")


class Migration(migrations.Migration):

    dependencies = [
        ("pulls", "0014_githubevent_taken_until"),
    ]

    operations = [
        migrations.AddField(
            model_name="pullrequest",
            name="assignees",
            # a database default, for the release before, which saves pull requests until it is replaced
            field=models.JSONField(
                blank=True, db_default=models.Value([], models.JSONField()), default=list
            ),
        ),
        migrations.RunPython(forget_etags, migrations.RunPython.noop),
    ]
