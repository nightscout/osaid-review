"""Who may start tests where. Every view asks here, and only here.

A project's access rules are evaluated through the GitHub gateway on the project's own
repository or team, never on the repository a pull request lives in (so there is no pull
request argument anywhere in this module). Passing any one rule is enough; a project with no
rules passes nobody. A rule that cannot be checked fails closed.

An administrator can also allow a person by hand: a group in the admin that carries the
project's permission (accounts.grants). That counts exactly as a passed rule does, everywhere a
decision is read, and is looked at first: GitHub is asked only about the projects a person was
not granted. It is read from the database on every request, never from the session's copy, so
adding or removing someone takes effect on their next page.

The answers for every project are kept in the session with the time they were checked, and
read again once they are older than settings.ACCESS_RECHECK_SECONDS. Starting and cancelling a
run do not go by that copy: they ask GitHub about the one project concerned there and then
(`decide_now`), so someone removed from a team or a repository cannot start anything on the
strength of an answer that is minutes old.
"""

import time
from dataclasses import asdict, dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest

from github import CannotCheck, Gateway, GitHubUnavailable, get_gateway, personal
from github.gateway import at_least
from registry import get_registry
from registry.model import Project, same_repo

from . import grants, session_token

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
    # Whether the person is part of the project: in one of its access teams, or with write access
    # to its root. That is what puts it in Your projects (with being asked to review one of its
    # pull requests, which is not known here); it does not let them start a test
    involved: bool = False
    # Allowed by an administrator's grant (accounts.grants), not by a rule GitHub answered
    granted: bool = False


def user_token(request: HttpRequest) -> str | None:
    """The person's GitHub token, for the permission rule and for nothing else. Real sign-in
    keeps it encrypted in the session (accounts.session_token). Signed in as the GitHub CLI's
    account (personal.signs_in_as_gh), it is the CLI's token. The invented people of local mode
    have none. Never log it, show it, or hand it to a driver.

    A request with an API token has none either: the person's GitHub token lives only in a
    browser's session, for 8 hours at most, and is never kept for a token. Their access is then
    read with the GitHub App's installation alone (github.live: team membership always is; a
    repository permission is where the App is installed on the repository), and a rule that
    could only be answered with their own token is a no (APP_ONLY_NOTE)."""
    if personal.signs_in_as_gh():
        try:
            return personal.personal_token() or None
        except GitHubUnavailable:
            return None  # the reads that need the CLI say so themselves
    if _api_token(request) is not None:
        return None
    return session_token.load(getattr(request, "session", None))


APP_ONLY_NOTE = (
    "An API token is checked through the osaid-review GitHub App, without your GitHub sign-in: "
    "where the App is not installed on {repo}, only a browser session can confirm your access."
)


def _api_token(request: HttpRequest):
    return getattr(request, "api_token", None)


class _TokenStore:
    """Where a token request keeps its access decisions: on the token's row, in the shape the
    session keeps them (`remember`), so the same code reads and writes both."""

    def __init__(self, token) -> None:
        self.token = token

    def get(self, key, default=None):
        return self.token.access or default

    def __setitem__(self, key, value) -> None:
        self.token.access = value
        type(self.token).objects.filter(pk=self.token.pk).update(access=value)


def _store(request: HttpRequest):
    """The session, or for a request with an API token, the token."""
    token = _api_token(request)
    if token is not None:
        return _TokenStore(token)
    return getattr(request, "session", None)


def _noted(request: HttpRequest, project: Project, decision: Decision) -> Decision:
    """A refusal for a token request whose project has a repository-permission rule says why it
    may differ from the browser's answer."""
    if decision.allowed or _api_token(request) is None:
        return decision
    repos = [rule.repo or project.root for rule in project.access if not rule.team]
    if not repos:
        return decision
    note = APP_ONLY_NOTE.format(repo=" or ".join(repos))
    return Decision(False, f"{decision.reason} {note}", decision.cannot_check, decision.involved)


def granted_decisions(user) -> dict[str, Decision]:
    """The projects an administrator has allowed this person in by hand, as decisions, read from
    the database now. The reason names the groups, since that is where an administrator would
    look."""
    registry = get_registry()
    decisions = {}
    for key, grant in grants.grants_for(user).items():
        if grant.groups:
            many = len(grant.groups) > 1
            reason = (
                f"an administrator added you to the group{'s' if many else ''} "
                f"{' and '.join(grant.groups)}"
            )
        else:
            reason = f"an administrator allowed you to start {registry.project(key).name} tests"
        # A tester an administrator added is part of the project, for Your projects too
        decisions[key] = Decision(True, reason, involved=True, granted=True)
    return decisions


def decide(project: Project, gateway: Gateway, login: str, token: str | None) -> Decision:
    """Evaluate one project's rules for one person, as GitHub answers them (an administrator's
    grant is not looked at here: see `decide_all`). GitHubUnavailable passes through.

    Whether they are involved in the project is worked out along the way: a team of its rules
    they are in, or write access to its root (read for the rule, or on its own when no rule
    asks about the root)."""
    needs: list[str] = []
    unchecked: list[str] = []
    allowed = ""
    involved = False
    root_known = False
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
                allowed = allowed or f"you are in {rule.team}"
                involved = True
        else:
            repo = rule.repo or project.root
            level = rule.permission or "write"
            needs.append(f"{level} access to {repo}")
            actual = gateway.repo_permission(repo, login, token)
            if at_least(actual, level):
                allowed = allowed or f"you have {actual} access to {repo}"
            if same_repo(repo, project.root):
                root_known = True
                involved = involved or at_least(actual, "write")
        if allowed and involved:
            break
    if not involved and not root_known:
        involved = at_least(gateway.repo_permission(project.root, login, token), "write")
    if allowed:
        return Decision(True, allowed, involved=involved)
    if not needs:
        return Decision(
            False,
            f"Nobody can start {project.name} tests: no access rule is set.",
            involved=involved,
        )
    reason = " ".join([f"Starting {project.name} tests needs {' or '.join(needs)}.", *unchecked])
    return Decision(False, reason, cannot_check=bool(unchecked), involved=involved)


def _stored(request: HttpRequest) -> tuple[dict[str, Decision], float] | None:
    """What the session remembers, if it is about this person and these projects."""
    session = _store(request)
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


def decide_all(
    gateway: Gateway, login: str, token: str | None, granted: dict[str, Decision] | None = None
) -> dict[str, Decision]:
    """The decision for every project, in the registry's order: the administrator's grant where
    there is one (`granted`, from `granted_decisions`), else GitHub's answer, read now. Raises
    GitHubUnavailable when GitHub has to be asked and cannot be reached."""
    granted = granted or {}
    return {
        p.key: granted.get(p.key) or decide(p, gateway, login, token)
        for p in get_registry().projects
    }


def may_use(gateway: Gateway, login: str) -> bool:
    """Whether the GitHub account `login`, someone other than the person asking, may use
    osaid-review: whether the gate would let them in now, by an administrator's grant or by one
    project's rule. It is asked about the owner of a fork (pulls.lookup.shown_by_address).

    Their own GitHub token is not at hand, so a rule is answered as for an API token: a team's
    membership always, a repository permission only where the GitHub App is installed on the
    repository. A rule only their own sign-in could answer is a no. A grant is read for the user
    of that name (a user's name is their GitHub login, kept so at every sign-in), or the one an
    administrator added under it. Stops at the first project that lets them in. Raises
    GitHubUnavailable when GitHub has to be asked and cannot be reached."""
    users = get_user_model().objects.filter(username__iexact=login, is_active=True)
    if any(grants.grants_for(user) for user in users):
        return True
    return any(decide(project, gateway, login, None).allowed for project in get_registry().projects)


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

    An administrator's grants are read from the database every time. GitHub's answers are read
    from the session while it is fresh, otherwise asked of GitHub again and kept; a grant the
    session remembers that has since been taken away makes it stale at once. If GitHub cannot be
    reached this raises GitHubUnavailable and leaves the session as it was: nobody is removed by
    an outage. Nobody signed in has no decisions."""
    if not request.user.is_authenticated:
        return {}
    granted = granted_decisions(request.user)
    stored = _stored(request)
    if stored is not None:
        decisions, checked = stored
        withdrawn = any(d.granted and key not in granted for key, d in decisions.items())
        if not withdrawn and 0 <= now() - checked < settings.ACCESS_RECHECK_SECONDS:
            return {key: granted.get(key, decision) for key, decision in decisions.items()}
    gateway = get_gateway()
    login = request.user.get_username()
    token = user_token(request)
    registry = get_registry()
    decisions = {
        key: _noted(request, registry.project(key), decision)
        for key, decision in decide_all(gateway, login, token, granted).items()
    }
    session = _store(request)
    if session is not None:
        remember(session, login, decisions, now())
    return decisions


def decide_now(request: HttpRequest, project_key: str) -> Decision | None:
    """The decision for one project, read now and never taken from the session: the
    administrator's grant if there is one, else GitHub's answer (one or two calls). It is what
    starting and cancelling a run go by. The session's copy of that project's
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
    decision = granted_decisions(request.user).get(project.key) or _noted(
        request, project, decide(project, get_gateway(), login, user_token(request))
    )
    stored = _stored(request)
    if stored is not None:
        decisions, checked = stored
        decisions[project.key] = decision
        remember(_store(request), login, decisions, checked)
    return decision


def start_projects(request: HttpRequest) -> frozenset[str]:
    """The keys of the projects the signed-in person may start tests in, as the session last
    knew them. Starting and cancelling ask GitHub again (`decide_now`)."""
    return frozenset(key for key, d in project_decisions(request).items() if d.allowed)


def expire(request: HttpRequest) -> None:
    """Make the next request ask GitHub again, keeping what is known until it answers."""
    stored = _stored(request)
    session = _store(request)
    if stored is not None and session is not None:
        remember(session, request.user.get_username(), stored[0], 0.0)
