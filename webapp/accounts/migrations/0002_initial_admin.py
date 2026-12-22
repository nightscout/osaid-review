"""Makes the GitHub login jwoglom an administrator (staff and superuser), as
`manage.py make_admin jwoglom` would, so that a new deployment has one without a shell on the
server. A person who has not signed in yet is added, and their first sign-in takes the row over.
The tests, which count the users they make, switch this off with INITIAL_ADMIN = False.
"""

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import migrations

LOGIN = "jwoglom"


def make_admin(apps, schema_editor):
    if not getattr(settings, "INITIAL_ADMIN", True):
        return
    users = apps.get_model(*settings.AUTH_USER_MODEL.split(".")).objects.using(
        schema_editor.connection.alias
    )
    user = users.filter(username__iexact=LOGIN).first()
    if user is None:
        user = users.create(username=LOGIN, password=make_password(None))
    user.is_staff = user.is_superuser = True
    user.save(update_fields=["is_staff", "is_superuser"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    # Going back takes nothing away: the person may have been an administrator before this.
    operations = [
        migrations.RunPython(make_admin, migrations.RunPython.noop),
    ]
