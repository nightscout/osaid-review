"""accounts keeps people in Django's own users and groups. Its one table is `GitHubRenewal`.

`ProjectAccess` is here only so that the permissions an administrator grants by hand (one per
project, "Can start <Project> tests": accounts.grants) have a model to belong to. It is never
saved or read, and no table is made for it.
"""

import uuid

from django.conf import settings
from django.db import models


class ProjectAccess(models.Model):
    class Meta:
        managed = False
        default_permissions = ()
        verbose_name = "project access"
        verbose_name_plural = "project access"

    def __str__(self) -> str:
        return "project access"


class GitHubRenewal(models.Model):
    """What keeps one session's GitHub token going (accounts.renewal, the only reader). `token`
    and `refresh` are encrypted. Not in the admin."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    token = models.TextField(blank=True, default="")  # "" until the first renewal
    refresh = models.TextField()
    expires_at = models.DateTimeField()  # of the token in use: this one, or first the session's
    ends_at = models.DateTimeField(db_index=True)  # the session's end
    tried_at = models.DateTimeField(null=True)  # when a page last had it renewed

    class Meta:
        default_permissions = ()
        verbose_name = "GitHub sign-in renewal"

    def __str__(self) -> str:
        return f"renewal until {self.ends_at:%Y-%m-%d}"
