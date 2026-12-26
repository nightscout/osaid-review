"""What is saved about pull requests: the repositories (one row each, however many projects list
them), the projects' repository lists, and the pull requests themselves. Plain ORM and JSONField
only, so the database can change.

A repository is one `Repository` row, keyed by GitHub's numeric id once GitHub has said it, and
found by its name ("owner/name", compared without regard to case) or by a name it had before a
rename or a transfer (`RepositoryName`). Everything else points at the row, so a renamed
repository keeps its pull requests, runs and sync state. Addresses (/pr/owner/name/1/, ?repo=)
always use the name, never the id."""

from django.db import models
from django.db.models.functions import Lower

FIRST_TIMERS = frozenset({"FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER"})


class Repository(models.Model):
    """One GitHub repository, with what fork resolution found out about it and when its open pull
    requests were last read.

    `github_id` is GitHub's numeric id, learned from what GitHub already returns (a pull request
    list or read, a repository read, the forks and row queries); empty until then. It only
    identifies the row and catches a rename: it is never shown and never in an address.
    `full_name` is the name GitHub gave last, in its case.

    The facts (`resolved_at` and the fields before it) are fork resolution's (pulls.membership),
    so the walk up a repository's parents happens once: `chain` holds the parents walked, nearest
    first, ending at the nearest one a project lists (or at the end of the walk); `ancestor` and
    `memberships` are what that gave when it was saved, as a list of {project, role}. They are
    kept settings.PULLS_KNOWN_REPO_SECONDS; `resolved_at` is empty for a repository never
    resolved.

    The sync bookkeeping (from `etag` on) is pulls.sync's: when the open pull requests were last
    read and the ETag GitHub gave then (`fetched_at` empty: never read). `refreshed_at` is when
    they were last read on purpose, whatever their age (the Refresh button, or sync_prs): saved
    here rather than in a process, so that every worker and every person shares the Refresh
    button's cooldown.

    The two halves are written by different code at different times, so each writes only its
    own columns (`save(update_fields=...)`)."""

    github_id = models.BigIntegerField(unique=True, null=True, blank=True)
    full_name = models.CharField(max_length=200)

    # fork resolution
    ancestor = models.CharField(max_length=200, blank=True, default="")
    memberships = models.JSONField(default=list)
    chain = models.JSONField(default=list)
    private = models.BooleanField(default=False)
    fork = models.BooleanField(default=False)
    parent = models.CharField(max_length=200, blank=True, default="")
    readable = models.BooleanField(default=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    # the open pull requests' sync
    etag = models.CharField(max_length=200, blank=True, default="")
    fetched_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    refreshed_at = models.DateTimeField(null=True, blank=True)

    FACTS = (
        "ancestor",
        "memberships",
        "chain",
        "private",
        "fork",
        "parent",
        "readable",
        "resolved_at",
    )
    SYNC = ("etag", "fetched_at", "last_error_at", "refreshed_at")

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("full_name"), name="repository_full_name_unique")
        ]
        verbose_name_plural = "repositories"

    def __str__(self) -> str:
        return self.full_name


class RepositoryName(models.Model):
    """A name a repository had before it was renamed or transferred, so that old links still find
    it (and /pr/<old name>/<n>/ redirects to the new one). A name belongs to the repository that
    held it last; one that a repository holds now is not here."""

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="names")
    name = models.CharField(max_length=200)
    left_at = models.DateTimeField()  # when the name was seen to change

    class Meta:
        constraints = [models.UniqueConstraint(Lower("name"), name="repositoryname_name_unique")]
        verbose_name = "former repository name"

    def __str__(self) -> str:
        return f"{self.name} (now {self.repository_id})"


class ProjectRepo(models.Model):
    """One repository a project lists, as found when discovery last ran (cached for an hour).

    `source` is "config" for the root and the extra repositories (kept so a changed config is
    noticed), "gitmodules" for the ones read from the root's `.gitmodules` and "org" for the
    ones listed among the root's owner's repositories."""

    project = models.CharField(max_length=64)
    repository = models.ForeignKey(
        Repository, on_delete=models.CASCADE, related_name="project_repos"
    )
    role = models.CharField(max_length=8)  # root | other
    source = models.CharField(max_length=16, default="config")
    # The branches the root's .gitmodules has the project's submodule follow in this repository
    # (`branch =`): its pull requests into other branches are not the project's unless asked
    # for. Empty: any branch (the root, the extra repositories, a submodule with no branch)
    branches = models.JSONField(default=list, blank=True)
    discovered_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "repository"], name="projectrepo_unique")
        ]
        verbose_name = "project repository"
        verbose_name_plural = "project repositories"

    def __str__(self) -> str:
        return f"{self.project}: {self.repository_id} ({self.role})"


class PullRequest(models.Model):
    """A pull request, once per repository however many projects use it. Never deleted: runs
    refer to it. One that is no longer in the open list is marked closed, and whether it was
    merged is read later (`merge_unread`).

    `repo` is not a column: it is the repository's name now (`repository.full_name`), so the
    pull request's address follows a rename. Querysets that show many pull requests
    `select_related("repository")`."""

    repository = models.ForeignKey(Repository, on_delete=models.PROTECT, related_name="pulls")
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
    # Logins GitHub lists as asked to review (a team is not a login: its members are the access
    # rule's business)
    requested_reviewers = models.JSONField(default=list, blank=True)
    # Logins it is assigned to on GitHub, changed here through github.assigner
    assignees = models.JSONField(
        default=list, db_default=models.Value([], models.JSONField()), blank=True
    )
    updated_at = models.DateTimeField()
    # When it was opened. Empty for one saved before this was kept, until its list is next read
    created_at = models.DateTimeField(null=True, blank=True)
    html_url = models.CharField(max_length=500, blank=True, default="")
    state = models.CharField(max_length=16, default="open")  # open | closed
    merged = models.BooleanField(default=False)
    # True while `merged` is not known: the pull request was marked closed because it left a
    # complete open list (pulls.sync), which does not say whether it was merged. Housekeeping's
    # closed_pulls step reads each such one from GitHub (pulls.closed) and clears it; so does any
    # read of the pull request itself (sync.store_pull)
    merge_unread = models.BooleanField(default=False)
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

    # The pull request's page (pulls.pagerefresh): it is drawn from the reads saved in `KeptRead`,
    # and those that are old are read again from GitHub after the page is sent. `page_check_at`
    # is when the last such check was asked for, `page_checked_at` when the last one finished
    # (`page_check_failed`: it could not reach GitHub), `page_changed_at` when one last found
    # something different from what was saved. The page asks about these (pr_views.sync_state)
    # and draws itself again when something changed.
    page_check_at = models.DateTimeField(null=True, blank=True)
    page_checked_at = models.DateTimeField(null=True, blank=True)
    page_check_failed = models.BooleanField(default=False)
    page_changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repository", "number"], name="pullrequest_unique")
        ]

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"

    @property
    def repo(self) -> str:
        """ "owner/name": the repository's name now."""
        return self.repository.full_name

    @property
    def is_open(self) -> bool:
        return self.state == "open"

    @property
    def shown_state(self) -> str:
        """The one state GitHub's label shows: "merged", "closed", "draft" or "open". A closed
        draft is "closed", as on GitHub."""
        if self.merged:
            return "merged"
        if not self.is_open:
            return "closed"
        return "draft" if self.draft else "open"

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


class KeptRead(models.Model):
    """One read the pull request's page made from GitHub (pulls.prdata: the pull request itself,
    its conversation, its review threads, its commits, its files, one commit's checks), as GitHub
    answered it at `fetched_at`. The page is drawn from these, so opening it never waits for
    GitHub once it has been opened before; one that is old is read again in the background
    (pulls.pagerefresh) and the page then shows what changed.

    `name` says which read; `args` is what it was asked with (JSON), and `key` a hash of both,
    unique per pull request. `value` is the answer, pickled (github.gateway's frozen dataclasses);
    one that no longer unpickles after a deploy counts as not kept. Housekeeping deletes rows
    nobody has read again for a while (housekeeping.run, KEPT_READ_DAYS)."""

    pull = models.ForeignKey(PullRequest, on_delete=models.CASCADE, related_name="kept_reads")
    name = models.CharField(max_length=40)
    key = models.CharField(max_length=64)
    args = models.JSONField(default=list)
    value = models.BinaryField()
    fetched_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["pull", "key"], name="keptread_unique")]
        indexes = [models.Index(fields=["fetched_at"], name="keptread_fetched")]

    def __str__(self) -> str:
        return f"{self.pull_id} {self.name} {self.args}"


class GitHubEvent(models.Model):
    """Something GitHub's webhook said happened (pulls.webhook), until pulls.events has read its
    repository again, and for an hour after so that a repeated delivery is recognised. Only what
    that needs is kept of what GitHub sent."""

    delivery = models.CharField(max_length=64, unique=True)  # X-GitHub-Delivery
    event = models.CharField(max_length=40)
    action = models.CharField(max_length=40, blank=True, default="")
    repository = models.ForeignKey(
        Repository, on_delete=models.CASCADE, related_name="github_events"
    )
    sha = models.CharField(max_length=64, blank=True, default="")  # the commit a check ran on
    received_at = models.DateTimeField()
    handled_at = models.DateTimeField(null=True, blank=True)  # empty: still waiting
    # Whose read is under way, or failed a moment ago: nobody else's to read until then
    taken_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            # The waiting events (empty) and the old ones
            models.Index(fields=["handled_at"], name="githubevent_handled"),
            # When a repository was last read
            models.Index(fields=["repository", "handled_at"], name="githubevent_repo_handled"),
        ]
        verbose_name = "GitHub event"

    def __str__(self) -> str:
        return f"{self.event} {self.action}".strip()
