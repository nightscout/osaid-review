from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("runs", "0006_public_runs"),
    ]

    operations = [
        migrations.AddField(
            model_name="testrun",
            name="gap",
            field=models.CharField(blank=True, db_default="", default="", max_length=120),
        ),
    ]
