"""What is saved about pull requests: the projects' repository lists, the answer to "which
project does this repository belong to", each repository's sync state and the pull requests
themselves. Plain ORM and JSONField only, so the database can change."""

from django.db import models

FIRST_TIMERS = frozenset({"FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER"})


class ProjectRepo(models.Model):
    """One repository a project lists, as found when discovery last ran (cached for an hour).

    `source` is "config" for the root and the extra repositories (kept so a changed config is
    noticed) and "gitmodules" for the ones read from the root's `.gitmodules`."""

    project = models.CharField(max_length=64)
    repo = models.CharField(max_length=200)
    role = models.CharField(max_length=8)  # root | other
    source = models.CharField(max_length=16, default="config")
    discovered_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "repo"], name="projectrepo_unique")
        ]

    def __str__(self) -> str:
        return f"{self.project}: {self.repo} ({self.role})"


class KnownRepo(models.Model):
    """What fork resolution found out about one repository, so the walk up its parents happens
    once. `chain` holds the parents walked, nearest first, ending at the nearest one a project
    lists (or at the end of the walk); `ancestor` and `memberships` are what that gave when it
    was saved, as a list of {project, role}."""

    full_name = models.CharField(max_length=200, unique=True)
    ancestor = models.CharField(max_length=200, blank=True, default="")
    memberships = models.JSONField(default=list)
    chain = models.JSONField(default=list)
    private = models.BooleanField(default=False)
    fork = models.BooleanField(default=False)
    parent = models.CharField(max_length=200, blank=True, default="")
    readable = models.BooleanField(default=True)
    resolved_at = models.DateTimeField()

    def __str__(self) -> str:
        return self.full_name


class RepoSync(models.Model):
    """When a repository's open pull requests were last read, and the ETag GitHub gave then."""

    repo = models.CharField(max_length=200, unique=True)
    etag = models.CharField(max_length=200, blank=True, default="")
    fetched_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.repo


class PullRequest(models.Model):
    """A pull request, once per repository however many projects use it. Never deleted: runs
    refer to it. One that is no longer in the open list is marked closed."""

    repo = models.CharField(max_length=200)
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=1000)
    body = models.TextField(blank=True, default="")
    author_login = models.CharField(max_length=200)
    author_association = models.CharField(max_length=40, blank=True, default="")
    draft = models.BooleanField(default=False)
    head_ref = models.CharField(max_length=500)
    head_sha = models.CharField(max_length=64)
    head_repo = models.CharField(max_length=200, blank=True, default="")  # empty: deleted
    is_fork = models.BooleanField(default=False)
    base_ref = models.CharField(max_length=500)
    labels = models.JSONField(default=list)
    updated_at = models.DateTimeField()
    html_url = models.CharField(max_length=500, blank=True, default="")
    state = models.CharField(max_length=16, default="open")  # open | closed
    merged = models.BooleanField(default=False)
    seen_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repo", "number"], name="pullrequest_unique")
        ]

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"

    @property
    def is_open(self) -> bool:
        return self.state == "open"

    @property
    def first_time(self) -> bool:
        return self.author_association in FIRST_TIMERS

    @property
    def short_sha(self) -> str:
        return self.head_sha[:7]

    @property
    def github_url(self) -> str:
        """Built here rather than taken from GitHub's reply, so it is always one pull request
        page of github.com."""
        return f"https://github.com/{self.repo}/pull/{self.number}"

    @property
    def path(self) -> str:
        return f"/pr/{self.repo}/{self.number}/"
