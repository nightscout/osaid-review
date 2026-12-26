from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("reviews", "0001_agentic_review"),
    ]

    operations = [
        # A default in the database too: the image before this one adds rows without the column
        migrations.AddField(
            model_name="agenticreview",
            name="attempts",
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
        migrations.AddField(
            model_name="agenticreview",
            name="lease_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
