from django.db import migrations, models


def mark_unread(apps, schema_editor):
    """Every closed pull request saved as not merged may have been closed by the lists' sync,
    which never said whether it was merged: housekeeping reads each from GitHub once."""
    PullRequest = apps.get_model("pulls", "PullRequest")
    PullRequest.objects.filter(state="closed", merged=False).update(merge_unread=True)


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0011_page_reads"),
    ]

    operations = [
        migrations.AddField(
            model_name="pullrequest",
            name="merge_unread",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_unread, migrations.RunPython.noop),
    ]
