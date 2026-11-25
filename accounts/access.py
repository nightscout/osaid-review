"""Who may start tests where. Every view asks here, and only here.

A project's access rules are evaluated through the GitHub gateway on the project's own
repository or team, never on the repository a pull request lives in (so there is no pull
request argument anywhere in this module). Passing any one rule is enough; a project with no
rules passes nobody. A rule that cannot be checked fails closed.

The answers for every project are kept in the session with the time they were checked, and
read again once they are older than settings.ACCESS_RECHECK_SECONDS.
"""

import time
from dataclasses import asdict, dataclass

from django.conf import settings
from django.http import HttpRequest

from github import CannotCheck, Gateway, get_gateway
from github.gateway import at_least
from registry import get_registry
from registry.model import Project

SESSION_KEY = "access"


def now() -> float:
    """The clock the cache goes by (a function so tests can move it)."""
    return time.time()


@dataclass(frozen=True)
class Decision:
    """Whether the person may start tests in one project, and why, in the words the interface
    uses."""

    allowed: bool
    reason: str
    # A rule that could not be evaluated, so the refusal is not a no from GitHub
    cannot_check: bool = False


def user_token(request: HttpRequest) -> str | None:
    """The person's GitHub token, for the permission rule. None in local mode; real sign-in
    supplies it from the session. It is never logged or shown."""
    return None


def decide(project: Project, gateway: Gateway, login: str, token: str | None) -> Decision:
    """Evaluate one project's rules for one person. GitHubUnavailable passes through."""
    needs: list[str] = []
    unchecked: list[str] = []
    for rule in project.access:
        if rule.team:
            org, _, slug = rule.team.partition("/")
            needs.append(f"membership of the team {rule.team}")
            try:
                member = gateway.team_membership(org, slug, login)
            except CannotCheck:
                unchecked.append(
                    f"The rule for the team {rule.team} cannot be checked because "
                    f"osaid-review is not installed in {org}."
                )
                continue
            if member:
                return Decision(True, f"you are in {rule.team}")
        else:
            repo = rule.repo or project.root
            level = rule.permission or "write"
            needs.append(f"{level} access to {repo}")
            actual = gateway.repo_permission(repo, login, token)
            if at_least(actual, level):
                return Decision(True, f"you have {actual} access to {repo}")
    if not needs:
        return Decision(False, f"Nobody can start {project.name} tests: no access rule is set.")
    reason = " ".join([f"Starting {project.name} tests needs {' or '.join(needs)}.", *unchecked])
    return Decision(False, reason, cannot_check=bool(unchecked))


def _stored(request: HttpRequest) -> tuple[dict[str, Decision], float] | None:
    """What the session remembers, if it is about this person and these projects."""
    session = getattr(request, "session", None)
    data = session.get(SESSION_KEY) if session is not None else None
    if not isinstance(data, dict) or data.get("login") != request.user.get_username():
        return None
    try:
        decisions = {key: Decision(**value) for key, value in data["decisions"].items()}
        checked = float(data["checked_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if set(decisions) != set(get_registry().project_keys):
        return None
    return decisions, checked


def _store(request: HttpRequest, decisions: dict[str, Decision], checked: float) -> None:
    session = getattr(request, "session", None)
    if session is None:
        return
    session[SESSION_KEY] = {
        "login": request.user.get_username(),
        "checked_at": checked,
        "allowed": sorted(key for key, d in decisions.items() if d.allowed),
        "decisions": {key: asdict(d) for key, d in decisions.items()},
    }


def project_decisions(request: HttpRequest) -> dict[str, Decision]:
    """The decision for every project, in the registry's order, for the signed-in person.

    Read from the session while it is fresh, otherwise asked of GitHub again and kept. If GitHub
    cannot be reached this raises GitHubUnavailable and leaves the session as it was: nobody
    is removed by an outage. Nobody signed in has no decisions."""
    if not request.user.is_authenticated:
        return {}
    stored = _stored(request)
    if stored is not None:
        decisions, checked = stored
        if 0 <= now() - checked < settings.ACCESS_RECHECK_SECONDS:
            return decisions
    gateway = get_gateway()
    login = request.user.get_username()
    token = user_token(request)
    decisions = {p.key: decide(p, gateway, login, token) for p in get_registry().projects}
    _store(request, decisions, now())
    return decisions


def start_projects(request: HttpRequest) -> frozenset[str]:
    """The keys of the projects the signed-in person may start tests in. Starting and
    cancelling are checked against this on the server, and nowhere else."""
    return frozenset(key for key, d in project_decisions(request).items() if d.allowed)


def expire(request: HttpRequest) -> None:
    """Make the next request ask GitHub again, keeping what is known until it answers."""
    stored = _stored(request)
    if stored is not None:
        _store(request, stored[0], 0.0)
