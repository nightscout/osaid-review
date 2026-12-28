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


class ProjectChoiceForYours(models.Model):
    """One person's say on whether a project is in their Your projects: always (`included`) or
    never. No row means automatic: the project is in it when they are part of it or have been
    asked to review one of its pull requests (pulls.listing.your_projects). It only says what is
    listed for them, never what they may see or start."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="yours_choices"
    )
    project = models.CharField(max_length=100)  # a registry project's key
    included = models.BooleanField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "project"], name="one_yours_choice")]

    def __str__(self) -> str:
        return f"{self.project} {'in' if self.included else 'out of'} {self.user}'s projects"


class TabRepos(models.Model):
    """One person's change to the repositories a project's or a group's tab lists for them: the
    usual ones but those named (`exclude`), or those named and no others (`only`). No row means
    the usual ones. A project's row also narrows that project in their Your projects, unless a
    "yours:<key>" row says otherwise for Your projects alone (there `usual` is the usual ones,
    whatever the tab has). It only says what is
    listed for them, never what they may see or start."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tab_repos"
    )
    # a registry project's key, "g:<number>", or "yours:<key>"
    tab = models.CharField(max_length=110)
    mode = models.CharField(max_length=10)  # hometabs.layout.EXCLUDE, ONLY or USUAL
    repos = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "tab"], name="one_tab_repos")]

    def __str__(self) -> str:
        return f"Repositories of {self.tab} for {self.user}"
