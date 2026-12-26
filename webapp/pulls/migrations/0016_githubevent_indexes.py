from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0015_pullrequest_assignees"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="githubevent",
            index=models.Index(fields=["handled_at"], name="githubevent_handled"),
        ),
        migrations.AddIndex(
            model_name="githubevent",
            index=models.Index(
                fields=["repository", "handled_at"], name="githubevent_repo_handled"
            ),
        ),
    ]
