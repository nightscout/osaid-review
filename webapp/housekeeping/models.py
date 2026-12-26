"""What housekeeping (manage.py housekeeping, every 6 hours) learned from GitHub, which the app
reads as the truth and never asks GitHub for itself: where each GitHub App is installed, and
whether App A's home installation reads public repositories outside itself. And a row per run,
saying what each step found or why it failed.

A step that fails leaves what the previous run saved, so a GitHub outage costs freshness, never
the state itself."""

from django.db import models
from django.db.models.functions import Lower

ALL = "all"
SELECTED = "selected"


class Installation(models.Model):
    """One installation of a connection's GitHub App: on an organisation or a user's account,
    over all its repositories or the selected ones (`repositories`, lower-cased
    "owner/name")."""

    connection = models.CharField(max_length=64)
    installation_id = models.BigIntegerField()
    account = models.CharField(max_length=200)  # the login, in GitHub's case
    account_type = models.CharField(max_length=16, blank=True, default="")  # Organization | User
    selection = models.CharField(max_length=8)  # ALL | SELECTED
    repositories = models.JSONField(default=list, blank=True)
    seen_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "installation_id"], name="installation_unique"
            ),
            models.UniqueConstraint(
                "connection", Lower("account"), name="installation_account_unique"
            ),
        ]
        verbose_name = "GitHub App installation"

    def __str__(self) -> str:
        return f"{self.connection} on {self.account}"

    def covers(self, full_name: str) -> bool:
        owner, _, _ = full_name.partition("/")
        if owner.lower() != self.account.lower():
            return False
        return self.selection == ALL or full_name.lower() in self.repositories


class Fact(models.Model):
    """A fact about GitHub that one run established, by name: for example
    `home_reads_public:nightscout`, whether that connection's home installation reads a public
    repository it is not installed on."""

    name = models.CharField(max_length=200, unique=True)
    value = models.JSONField()
    checked_at = models.DateTimeField()

    class Meta:
        verbose_name = "GitHub fact"

    def __str__(self) -> str:
        return self.name


class Run(models.Model):
    """One run of manage.py housekeeping: when, and each step's outcome
    ({"step": ..., "ok": bool, "detail": ..., "seconds": ...}), in order."""

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    steps = models.JSONField(default=list)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "housekeeping run"

    def __str__(self) -> str:
        return f"housekeeping {self.started_at:%Y-%m-%d %H:%M}"


class RepoReader(models.Model):
    """Whether one person may read one private repository, as GitHub last said
    (accounts.repo_readers): asked when they sign in (after the first time, in the background:
    accounts.recheck), and again on every housekeeping run. A page only
    reads these rows and never asks GitHub itself. `login` and `repo` ("owner/name") are
    lower-cased."""

    login = models.CharField(max_length=100)
    repo = models.CharField(max_length=200)
    allowed = models.BooleanField()
    checked_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["login", "repo"], name="repo_reader_unique"),
        ]
        verbose_name = "private repository reader"

    def __str__(self) -> str:
        return f"{self.login} {'reads' if self.allowed else 'cannot read'} {self.repo}"


class AccessDecision(models.Model):
    """One person's access to every project, as the gate goes by (accounts.access): worked out
    when they sign in (after the first time, in the background: accounts.recheck) and again on
    every housekeeping run, so that no page asks GitHub. `login`
    is lower-cased. `kind` says whose answers they are: "browser" for a browser session, read
    with the person's own GitHub token at sign-in, and "app" for an API or MCP token, read with
    the GitHub App's installation alone. `decisions` maps each project's key to its decision
    (accounts.access.Decision, as a dict)."""

    BROWSER = "browser"
    APP = "app"
    KINDS = [(BROWSER, "Browser session"), (APP, "API or MCP token")]

    login = models.CharField(max_length=100)
    kind = models.CharField(max_length=7, choices=KINDS)
    decisions = models.JSONField(default=dict)
    checked_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["login", "kind"], name="access_decision_unique"),
        ]
        verbose_name = "project access decision"

    def __str__(self) -> str:
        allowed = sorted(key for key, d in self.decisions.items() if d.get("allowed"))
        return f"{self.login} ({self.kind}): {', '.join(allowed) or 'no project'}"
