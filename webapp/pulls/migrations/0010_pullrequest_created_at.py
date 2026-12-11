from django.db import migrations, models


def forget_etags(apps, schema_editor):
    """GitHub answers "not modified" to a list read with the saved ETag, and nothing is saved
    then. Without it the next read of each repository saves its open pull requests again, with
    when each was opened."""
    apps.get_model("pulls", "Repository").objects.exclude(etag="").update(etag="")


class Migration(migrations.Migration):

    dependencies = [
        ("pulls", "0009_admin_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="pullrequest",
            name="created_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(forget_etags, migrations.RunPython.noop),
    ]
