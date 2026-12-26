from django.db import migrations, models

import publicruns.fields


class Migration(migrations.Migration):
    dependencies = [
        ("runs", "0005_testrun_comment_posted"),
    ]

    operations = [
        # The database fills these in: each past run gets an ID of its own, and so does one the image
        # before this adds without the column. No past run gets a status line: "" is none
        migrations.AddField(
            model_name="testrun",
            name="run_uuid",
            field=models.CharField(
                db_default=publicruns.fields.RandomRunUuid(),
                default=publicruns.fields.new_run_uuid,
                editable=False,
                max_length=64,
                unique=True,
            ),
        ),
        migrations.AddField(
            model_name="testrun",
            name="status_line",
            field=models.CharField(blank=True, db_default="", default="", max_length=16),
        ),
        migrations.AddField(
            model_name="testrun",
            name="public_url",
            field=models.CharField(blank=True, db_default="", default="", max_length=500),
        ),
        migrations.AddField(
            model_name="testrun",
            name="status_comment_url",
            field=models.CharField(blank=True, db_default="", default="", max_length=500),
        ),
        migrations.AddField(
            model_name="testrun",
            name="status_error",
            field=models.CharField(blank=True, db_default="", default="", max_length=300),
        ),
    ]
