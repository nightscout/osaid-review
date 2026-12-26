"""manage.py housekeeping: ask GitHub what changes rarely, and save it as the truth the app reads
(housekeeping.models). Run every 6 hours by a Serverless Job, and once by each deploy, after the
migrations and before the container switches (docs/deployment.md, "Housekeeping").

The steps, in order, each on its own: one that fails keeps what the previous run saved and does
not stop the others.

- installations: every installation of each connection's GitHub App, in one listing per App (and
  the repositories of an installation on selected ones). Where App A is installed decides which
  token reads a repository and how access is checked (github.live.token_for).
- repo_privacy: which repositories App A's installations cover are private, as each
  installation lists them. A private one is shown only to people who can read it on GitHub
  (accounts.repo_access); one App A is not installed on is read with a public-only token, so it is
  public or not read at all.
- discovery: each project's found repositories: those its root's `.gitmodules` includes, or
  every repository of its root's owner (pulls.discovery).
- repo_readers: for everyone who has signed in, which private repositories they may read
  (accounts.repo_readers), so that no page has to ask GitHub. Their sign-in checks too.
- access_decisions: for everyone who has signed in, which projects they may start tests in
  (accounts.access.refresh), so that no page has to ask GitHub. Their sign-in checks too.
- home_reads_public: whether App A's home installation reads a public repository it is not
  installed on (plan 7.1, "Verify first"), probed on the projects' own repositories.
- closed_pulls: for each pull request the lists' sync marked closed (it left the open list, which
  does not say whether it was merged), GitHub's own state read and saved (pulls.closed), so the
  pages, the API and the MCP tools show it merged or closed as GitHub does.
- sessions: expired sessions deleted (Django's clearsessions), and the GitHub sign-ins kept for
  them (accounts.renewal).
- page_reads: the pull request pages' saved reads (pulls.KeptRead) not read from GitHub for two
  weeks deleted (pulls.pagerefresh.prune): their pages have not been opened since.
- github_events: the webhook's events received over a week ago deleted (pulls.events.prune).

A failure GitHub caused (an outage, a refusal) is recorded and the run still succeeds, so an
outage never blocks a deploy; anything else is a bug, and the run fails after the other steps.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.utils import timezone

from github import GitHubError, apps, get_gateway
from osaid_review import timing
from osaid_review.localmode import LIVE_READ, OFFLINE
from pulls import discovery
from registry import get_registry
from registry.model import DISCOVERING_MODES

from . import state
from .models import Run

logger = logging.getLogger(__name__)

PROBES = 3  # repositories tried for home_reads_public before deciding it does not


@dataclass
class Outcome:
    step: str
    ok: bool
    detail: str
    seconds: float
    bug: bool = False

    def as_dict(self) -> dict:
        return {
            "step": self.step,
            "ok": self.ok,
            "detail": self.detail,
            "seconds": round(self.seconds, 3),
        }


def _uses_apps() -> bool:
    """Whether this setup reads GitHub through the Apps. Offline local mode reads invented
    fixtures, and live-read local mode a personal token: neither has installations."""
    return settings.LOCAL_MODE not in (OFFLINE, LIVE_READ)


def installations() -> str:
    if not _uses_apps():
        return "skipped: this setup reads GitHub without the Apps"
    found = []
    for connection in get_registry().connections:
        try:
            app = apps.app_for(connection.name)
        except ImproperlyConfigured:
            found.append(f"{connection.name}: not configured")
            continue
        listed = app.list_installations()
        count = state.save_installations(connection.name, listed)
        accounts = ", ".join(sorted(e["account"] for e in listed)) or "none"
        found.append(f"{connection.name}: {count} ({accounts})")
    return "; ".join(found)


def repo_privacy() -> str:
    if not _uses_apps():
        return "skipped: this setup reads GitHub without the Apps"
    connection = get_registry().default_connection.name
    try:
        app = apps.app_for(connection)
    except ImproperlyConfigured:
        return f"{connection}: not configured"
    found: dict[str, bool] = {}
    for installation_id in state.installation_ids(connection):
        found.update(app.installation_privacy(installation_id))
    private, public = state.save_repo_privacy(connection, found)
    return f"{connection}: {private} private, {public} public"


def discover() -> str:
    gateway = get_gateway()
    found = []
    for project in get_registry().projects:
        if project.discover not in DISCOVERING_MODES:
            continue
        repos = discovery.refresh(project, gateway)
        found.append(f"{project.key}: {len(repos)}")
    return "; ".join(found) or "no project discovers"


def home_reads_public() -> str:
    if not _uses_apps():
        return "skipped: this setup reads GitHub without the Apps"
    connection = get_registry().default_connection.name
    try:
        app = apps.app_for(connection)
    except ImproperlyConfigured:
        return f"{connection}: not configured"
    if not app.creds.installation_id:
        return f"{connection}: no home installation"
    candidates = []
    for project in get_registry().projects:
        for entry in discovery.project_repos(project):
            if state.installation_for_repo(connection, entry.repo) is None:
                candidates.append(entry.repo)
    if not candidates:
        return f"{connection}: installed on every repository the projects list; nothing to probe"
    tried = []
    for repo in dict.fromkeys(candidates):
        if len(tried) == PROBES:
            break
        tried.append(repo)
        if app.probe_home_reads_public(repo):
            state.save_home_reads_public(connection, True)
            return f"{connection}: reads public repositories (read {repo})"
    state.save_home_reads_public(connection, False)
    return f"{connection}: does not read public repositories (tried {', '.join(tried)})"


def repo_readers() -> str:
    from accounts import repo_readers as readers

    return readers.refresh_everyone()


def access_decisions() -> str:
    from accounts import access

    return access.refresh_everyone()


def closed_pulls() -> str:
    from pulls import closed

    return closed.settle(get_gateway())


def sessions() -> str:
    from accounts import renewal

    call_command("clearsessions")
    renewal.prune()
    return "expired sessions deleted"


def page_reads() -> str:
    from pulls import pagerefresh

    return f"{pagerefresh.prune()} old saved reads deleted"


def github_events() -> str:
    from pulls import events

    return f"{events.prune()} old events deleted"


STEPS: tuple[tuple[str, Callable[[], str]], ...] = (
    ("installations", installations),
    ("repo_privacy", repo_privacy),
    ("discovery", discover),
    ("repo_readers", repo_readers),
    ("access_decisions", access_decisions),
    ("home_reads_public", home_reads_public),
    ("closed_pulls", closed_pulls),
    ("sessions", sessions),
    ("page_reads", page_reads),
    ("github_events", github_events),
)


def _step(name: str, work: Callable[[], str]) -> Outcome:
    with timing.work("housekeeping") as stats:
        try:
            detail = work()
            ok, bug = True, False
        except GitHubError as error:
            detail = f"GitHub: {error}"
            ok, bug = False, False
        except Exception as error:  # a bug: the other steps still run, and the run fails
            logger.exception("housekeeping step %s failed", name)
            detail = f"{type(error).__name__}: {error}"
            ok, bug = False, True
        stats.note(part=name, outcome="ok" if ok else "failed")
        return Outcome(name, ok, detail, stats.seconds, bug)


def run(only: list[str] | None = None) -> tuple[Run, bool]:
    """Run the steps (all, or those named in `only`) and save the run. Returns the run and
    whether it succeeded: False only when a step failed for a reason other than GitHub."""
    record = Run.objects.create(started_at=timezone.now())
    outcomes = []
    for name, work in STEPS:
        if only and name not in only:
            continue
        outcome = _step(name, work)
        outcomes.append(outcome)
        (logger.info if outcome.ok else logger.warning)(
            "housekeeping %s %s in %.1f s: %s",
            outcome.step,
            "ok" if outcome.ok else "failed",
            outcome.seconds,
            outcome.detail,
        )
    record.steps = [o.as_dict() for o in outcomes]
    record.ok = all(o.ok for o in outcomes)
    record.finished_at = timezone.now()
    record.save(update_fields=["steps", "ok", "finished_at"])
    return record, not any(o.bug for o in outcomes)
