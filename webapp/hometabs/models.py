from django.conf import settings
from django.db import models


class TabSettings(models.Model):
    """One person's tabs over the pull request lists, as they last arranged them: which tabs are
    shown and in what order, their own groups, and the tab the home page opens on
    (hometabs.layout reads and writes `layout`). Nobody has a row until they change something."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tab_settings"
    )
    layout = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Tabs of {self.user}"
