"""Who may start tests where. Every view asks here, and only here.

A project's access rules are evaluated through the GitHub gateway on the project's own
repository or team, never on the repository a pull request lives in (so there is no pull
request argument anywhere in this module). Passing any one rule is enough; a project with no
rules passes nobody. A rule that cannot be checked fails closed.

The answers for every project are kept in the session with the time they were checked, and
read again once they are older than settings.ACCESS_RECHECK_SECONDS. Starting and cancelling a
run do not go by that copy: they ask GitHub about the one project concerned there and then
(`decide_now`), so someone removed from a team or a repository cannot start anything on the
strength of an answer that is minutes old.
"""

import time
from dataclasses import asdict, dataclass

from django.conf import settings
from django.http import HttpRequest

from github import CannotCheck, Gateway, GitHubUnavailable, get_gateway, personal
from github.gateway import at_least
from registry import get_registry
from registry.model import Project

from . import session_token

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
    """The person's GitHub token, for the permission rule and "Your repositories" and for
    nothing else. Real sign-in keeps it encrypted in the session (accounts.session_token).
    Signed in as the GitHub CLI's account (personal.signs_in_as_gh), it is the CLI's token. The
    invented people of local mode have none. Never log it, show it, or hand it to a driver."""
    if personal.signs_in_as_gh():
        try:
            return personal.personal_token() or None
        except GitHubUnavailable:
            return None  # the reads that need the CLI say so themselves
    return session_token.load(getattr(request, "session", None))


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


def decide_all(gateway: Gateway, login: str, token: str | None) -> dict[str, Decision]:
    """The decision for every project, in the registry's order, read from GitHub now. Raises
    GitHubUnavailable when GitHub cannot be reached."""
    return {p.key: decide(p, gateway, login, token) for p in get_registry().projects}


def remember(session, login: str, decisions: dict[str, Decision], checked: float) -> None:
    """Keep the decisions in the session with the time they were checked."""
    session[SESSION_KEY] = {
        "login": login,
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
    decisions = decide_all(gateway, login, token)
    session = getattr(request, "session", None)
    if session is not None:
        remember(session, login, decisions, now())
    return decisions


def decide_now(request: HttpRequest, project_key: str) -> Decision | None:
    """The decision for one project, asked of GitHub now and never taken from the session: what
    starting and cancelling a run go by (one or two calls). The session's copy of that project's
    decision is brought up to date with the answer, so the pages agree with it; the time of the
    session's check stays as it was, since the other projects were not asked again.

    None for nobody signed in and for a project the registry does not have. Raises
    GitHubUnavailable when GitHub cannot be reached, leaving the session as it was: the caller
    refuses, and starts or stops nothing."""
    if not request.user.is_authenticated:
        return None
    try:
        project = get_registry().project(project_key)
    except KeyError:
        return None
    login = request.user.get_username()
    decision = decide(project, get_gateway(), login, user_token(request))
    stored = _stored(request)
    if stored is not None:
        decisions, checked = stored
        decisions[project.key] = decision
        remember(request.session, login, decisions, checked)
    return decision


def start_projects(request: HttpRequest) -> frozenset[str]:
    """The keys of the projects the signed-in person may start tests in, as the session last
    knew them. Starting and cancelling ask GitHub again (`decide_now`)."""
    return frozenset(key for key, d in project_decisions(request).items() if d.allowed)


def expire(request: HttpRequest) -> None:
    """Make the next request ask GitHub again, keeping what is known until it answers."""
    stored = _stored(request)
    session = getattr(request, "session", None)
    if stored is not None and session is not None:
        remember(session, request.user.get_username(), stored[0], 0.0)
