from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("pulls", "0013_githubevent"),
    ]

    operations = [
        migrations.AddField(
            model_name="githubevent",
            name="taken_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
