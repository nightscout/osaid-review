"""accounts keeps people in Django's own users and groups and has no table of its own.

`ProjectAccess` is here only so that the permissions an administrator grants by hand (one per
project, "Can start <Project> tests": accounts.grants) have a model to belong to. It is never
saved or read, and no table is made for it.
"""

from django.db import models


class ProjectAccess(models.Model):
    class Meta:
        managed = False
        default_permissions = ()
        verbose_name = "project access"
        verbose_name_plural = "project access"

    def __str__(self) -> str:
        return "project access"
