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
    """When a repository's open pull requests were last read, and the ETag GitHub gave then.
    `refreshed_at` is when they were last read on purpose, whatever their age (the Refresh
    button, or sync_prs): saved here rather than in a process, so that every worker and every
    person shares the Refresh button's cooldown."""

    repo = models.CharField(max_length=200, unique=True)
    etag = models.CharField(max_length=200, blank=True, default="")
    fetched_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    refreshed_at = models.DateTimeField(null=True, blank=True)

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

    # Not a column: True on the instance lookup.load_pull returns when it was asked to read the
    # pull request from GitHub and could not, so this is the copy saved at `seen_at`
    saved_copy = False

    # What the lists show beyond the pull request itself (github.RowFacts), read on its own
    # schedule. They describe the commit named in `facts_sha`; once the pull request has moved on
    # to another head they are not current and are not shown.
    checks_state = models.CharField(max_length=16, blank=True, default="")  # ROLLUP_STATES or ""
    checks_failed = models.PositiveIntegerField(default=0)
    checks_running = models.PositiveIntegerField(default=0)
    checks_passed = models.PositiveIntegerField(default=0)
    review_decision = models.CharField(max_length=24, blank=True, default="")
    comment_count = models.PositiveIntegerField(default=0)
    # Who other than the author reviewed or commented: [[login, stance], ...] (RowFacts.people)
    people = models.JSONField(default=list, blank=True)
    additions = models.PositiveIntegerField(default=0)
    deletions = models.PositiveIntegerField(default=0)
    facts_sha = models.CharField(max_length=64, blank=True, default="")
    facts_at = models.DateTimeField(null=True, blank=True)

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
    def facts_current(self) -> bool:
        """Whether the saved facts are about the commit the pull request is at now."""
        return self.facts_at is not None and self.facts_sha == self.head_sha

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
