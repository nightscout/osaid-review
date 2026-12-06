"""What a project follows a submodule on, and who is asked to review a pull request.

`ProjectRepo.branches` is filled by the next discovery (housekeeping, every 6 hours); until then
every branch counts, as before. `PullRequest.requested_reviewers` is filled by the next read of
each repository's pull requests, and a list GitHub says is unchanged (its ETag) would never bring
them, so the saved ETags go: every repository is read again once."""

from django.db import migrations, models


def read_again(apps, schema_editor):
    apps.get_model("pulls", "Repository").objects.update(etag="")


class Migration(migrations.Migration):
    dependencies = [("pulls", "0007_repository_keys")]

    operations = [
        migrations.AddField(
            model_name="projectrepo",
            name="branches",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="pullrequest",
            name="requested_reviewers",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(read_again, migrations.RunPython.noop),
    ]
