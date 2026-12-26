"""Who may start tests where. Every view asks here, and only here.

A project's access rules are evaluated through the GitHub gateway on the project's own
repository or team, never on the repository a pull request lives in (so there is no pull
request argument anywhere in this module). Passing any one rule is enough; a project with no
rules passes nobody. A rule that cannot be checked fails closed.

An administrator can also allow a person by hand: a group in the admin that carries the
project's permission (accounts.grants). That counts exactly as a passed rule does, everywhere a
decision is read, and is looked at first: GitHub is asked only about the projects a person was
not granted. It is read from the database on every request, never from the saved answers, so
adding or removing someone takes effect on their next page.

The answers for every project are worked out when the person signs in and again on every
housekeeping run, and saved (housekeeping.models.AccessDecision), so that no page asks GitHub:
a page reads the saved answers once per request. Only a first sign-in waits for GitHub: after
that the saved answers let the person in (`lets_back_in`), and are read again in the background
(accounts.recheck). A browser session goes by the answers read
with the person's own GitHub token at sign-in; an API or MCP token by those read with the GitHub
App's installation alone (`user_token`). Housekeeping, which has no one's own token, reads the
App's answers for everyone, and brings a browser's answers up to date for every project whose
rules the App alone can answer (`refresh`). Someone given or refused access on GitHub is let in
or out after their next sign-in or the next housekeeping run (every 6 hours); someone refused
everywhere is asked about again once their answers are older than
settings.ACCESS_RECHECK_SECONDS, so that access given since lets them in. Answers saved before
an administrator took a grant away are read again at once.

Starting and cancelling a run do not go by the saved answers: they ask GitHub about the one
project concerned there and then (`decide_now`), so someone removed from a team or a repository
cannot start anything on the strength of an answer that is hours old.

A session lasts 7 days, and the person's GitHub token is renewed until then (accounts.renewal).
GitHub can refuse that, when the person has revoked it there, say. A rule the App can answer is
then answered as before. One that only the person's own token can answer is never taken for a no:
the saved answer stands (`_kept`), and starting or cancelling asks the person to sign in with
GitHub again (`SignInAgain`).
"""

import logging
import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest

from github import CannotCheck, Gateway, GitHubError, GitHubUnavailable, get_gateway, personal
from github.gateway import at_least
from osaid_review import timing
from registry import get_registry
from registry.model import Project, same_repo

from . import grants, renewal, session_token

logger = logging.getLogger(__name__)

BROWSER = "browser"  # housekeeping.models.AccessDecision.BROWSER
APP = "app"  # housekeeping.models.AccessDecision.APP
_MEMO = "_osaid_access_decisions"  # on the request: the decisions, read once per request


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
    # Not known: only a new sign-in with GitHub can say (`_kept`)
    sign_in: bool = False


SIGN_IN_TO_CHECK = (
    "Sign in with GitHub again to check whether you can start {name} tests: "
    "GitHub no longer accepts your last sign-in."
)


class SignInAgain(Exception):
    """Only the person's own GitHub token could answer, and theirs has expired and cannot be
    renewed. Not a refusal: nothing is saved."""


def user_token(request: HttpRequest, *, renew: bool = True) -> str | None:
    """The person's GitHub token, for the permission rule and for nothing else. Real sign-in
    keeps it encrypted in the session (accounts.session_token). Signed in as the GitHub CLI's
    account (personal.signs_in_as_gh), it is the CLI's token. The invented people of local mode
    have none. Never log it, show it, or hand it to a driver.

    A request with an API token has none either: the person's GitHub token lives only in a
    browser's session, and is never kept for a token. Their access is then
    read with the GitHub App's installation alone (github.live: team membership always is; a
    repository permission is where the App is installed on the repository), and a rule that
    could only be answered with their own token is a no (APP_ONLY_NOTE).

    One that has expired is renewed with GitHub (GitHubUnavailable when it cannot be asked),
    unless `renew` is False, for a question the App can answer without it."""
    if personal.signs_in_as_gh():
        try:
            return personal.personal_token() or None
        except GitHubUnavailable:
            return None  # the reads that need the CLI say so themselves
    if _api_token(request) is not None:
        return None
    session = getattr(request, "session", None)
    token = session_token.load(session)
    if token is not None:
        return token
    row = renewal.held(session)
    if row is None:
        return None
    return renewal.token_of(row) or (renewal.renew(row.pk) if renew else None)


APP_ONLY_NOTE = (
    "An API token is checked through the osaid-review GitHub App, without your GitHub sign-in: "
    "where the App is not installed on {repo}, only a browser session can confirm your access."
)


def _api_token(request: HttpRequest):
    return getattr(request, "api_token", None)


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


@timing.timed("access_check")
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


def _kind(request: HttpRequest) -> str:
    """Whose answers the request goes by: an API or MCP token's (the App's alone), or a browser
    session's."""
    return APP if _api_token(request) is not None else BROWSER


def _parse(value) -> dict[str, Decision] | None:
    try:
        return {key: Decision(**item) for key, item in value.items()}
    except (AttributeError, TypeError, ValueError):
        return None


def _last_saved(login: str, kind: str) -> tuple[dict[str, Decision], float] | None:
    """What `saved` gives, even if saved before a project was added or removed."""
    from housekeeping.models import AccessDecision

    row = AccessDecision.objects.filter(login=login.lower(), kind=kind).first()
    if row is None:
        return None
    decisions = _parse(row.decisions)
    if decisions is None:
        return None
    return decisions, row.checked_at.timestamp()


def _current(decisions: dict[str, Decision]) -> bool:
    return set(decisions) == set(get_registry().project_keys)


def saved(login: str, kind: str) -> tuple[dict[str, Decision], float] | None:
    """The saved decisions of that kind for the person, and when they were read (a time from
    `now`), or None when there are none, or they are of another set of projects."""
    found = _last_saved(login, kind)
    return found if found is not None and _current(found[0]) else None


def save(login: str, kind: str, decisions: dict[str, Decision], checked: float | None = None):
    """Keep the decisions of that kind for the person, read at `checked` (now if not given)."""
    from housekeeping.models import AccessDecision

    moment = datetime.fromtimestamp(now() if checked is None else checked, UTC)
    AccessDecision.objects.update_or_create(
        login=login.lower(),
        kind=kind,
        defaults={
            "decisions": {key: asdict(d) for key, d in decisions.items()},
            "checked_at": moment,
        },
    )


def _withdrawn(decisions: dict[str, Decision], granted: dict[str, Decision]) -> bool:
    """Whether the decisions count on an administrator's grant that has since been taken away."""
    return any(d.granted and key not in granted for key, d in decisions.items())


def lets_back_in(user, login: str) -> bool:
    """Whether the saved answers let `user`, whose GitHub account signs in now as `login`, back in
    without asking GitHub first. False when they let them in nowhere, since access may have been
    given since, and when there are none a page could go by (`project_decisions`).

    Answers are saved by login, and a login given up on GitHub can be taken by someone else, so
    they count only for the user who already goes by it."""
    if user.get_username().lower() != login.lower():
        return False
    found = saved(login, BROWSER)
    if found is None:
        return False
    decisions, checked = found
    granted = granted_decisions(user)
    if checked <= 0 or _withdrawn(decisions, granted):
        return False
    return bool(granted) or any(d.allowed for d in decisions.values())


def _for_request(request: HttpRequest, decisions: dict[str, Decision], granted) -> dict:
    """The saved decisions as the request sees them: an administrator's grant where there is
    one, and a token's refusals saying why they may differ from the browser's."""
    registry = get_registry()
    return {
        key: granted.get(key) or _noted(request, registry.project(key), decision)
        for key, decision in decisions.items()
    }


def app_reads(gateway: Gateway, repo: str) -> bool:
    """Whether the GitHub App alone answers a person's permission on the repository as their own
    token would (github: answers_permission)."""
    try:
        return bool(gateway.answers_permission(repo))
    except (AttributeError, GitHubError):
        return False


def _needs_own_token(gateway: Gateway, project: Project) -> bool:
    """Whether one of the project's rules is answered only to the person's own token: a
    repository permission where the App is not installed on the repository."""
    return any(
        not app_reads(gateway, rule.repo or project.root)
        for rule in project.access
        if not rule.team
    )


def _kept(
    gateway: Gateway, project: Project, answer: Decision, before: Decision | None
) -> Decision:
    """What a browser goes by when `answer` was read without the person's own token: the answer,
    where the App alone can give it, or where it lets them in; else what was saved (`before`),
    their sign-in's answer. With none, or only a grant since taken away, it is not known until
    they sign in again. Whether they are part of a project whose root the App is not installed on
    is kept too."""
    if answer.granted:
        return answer
    if before is not None and not app_reads(gateway, project.root):
        answer = replace(answer, involved=answer.involved or before.involved)
    if answer.allowed or not _needs_own_token(gateway, project):
        return answer
    if before is not None and not before.granted:
        return before
    reason = SIGN_IN_TO_CHECK.format(name=project.name)
    return Decision(False, reason, cannot_check=True, involved=answer.involved, sign_in=True)


def project_decisions(request: HttpRequest) -> dict[str, Decision]:
    """The decision for every project, in the registry's order, for the signed-in person.

    An administrator's grants are read from the database, once per request. GitHub's answers are
    the ones saved at sign-in or by housekeeping. They are asked of GitHub now only when none
    are saved, when a grant they counted on has since been taken away, when `expire` marked
    them, or when they let the person into no project and are older than
    settings.ACCESS_RECHECK_SECONDS; the new answers
    are then saved. If GitHub cannot be reached this raises GitHubUnavailable and leaves what is
    saved as it was: nobody is removed by an outage. Nor is anybody by their token's expiry: what
    only it could answer stays as it was saved (`_kept`). Nobody signed in has no decisions."""
    if not request.user.is_authenticated:
        return {}
    memo = getattr(request, _MEMO, None)
    if memo is not None:
        return memo
    granted = granted_decisions(request.user)
    login = request.user.get_username()
    kind = _kind(request)
    found = _last_saved(login, kind)
    if found is not None and _current(found[0]):
        decisions, checked = found
        refused = not any(d.allowed for d in decisions.values()) and not granted
        stale = not 0 <= now() - checked < settings.ACCESS_RECHECK_SECONDS
        if checked > 0 and not _withdrawn(decisions, granted) and not (refused and stale):
            result = _for_request(request, decisions, granted)
            setattr(request, _MEMO, result)
            return result
    gateway = get_gateway()
    asked = [p for p in get_registry().projects if p.key not in granted]
    own = any(_needs_own_token(gateway, project) for project in asked)
    token = user_token(request, renew=own)
    decisions = decide_all(gateway, login, token, granted)
    if kind == BROWSER and token is None:
        before = found[0] if found is not None else {}
        projects = get_registry().projects
        decisions = {
            p.key: _kept(gateway, p, decisions[p.key], before.get(p.key)) for p in projects
        }
    save(login, kind, decisions)
    result = _for_request(request, decisions, granted)
    setattr(request, _MEMO, result)
    return result


def decide_now(request: HttpRequest, project_key: str) -> Decision | None:
    """The decision for one project, read now and never taken from what is saved: the
    administrator's grant if there is one, else GitHub's answer (one or two calls). It is what
    starting and cancelling a run go by. The saved decision for that project is brought up to
    date with the answer, so the pages agree with it; the time of the saved check stays as it
    was, since the other projects were not asked again.

    None for nobody signed in and for a project the registry does not have. Raises
    GitHubUnavailable when GitHub cannot be reached, and SignInAgain when only the person's own
    token could answer and there is none, leaving what is saved as it was: the caller refuses,
    and starts or stops nothing."""
    if not request.user.is_authenticated:
        return None
    try:
        project = get_registry().project(project_key)
    except KeyError:
        return None
    login = request.user.get_username()
    granted = granted_decisions(request.user).get(project.key)
    gateway, kind = get_gateway(), _kind(request)
    token = user_token(request, renew=not granted and _needs_own_token(gateway, project))
    answer = granted or decide(project, gateway, login, token)
    found = saved(login, kind)
    if kind == BROWSER and token is None:
        if not answer.allowed and _needs_own_token(gateway, project):
            raise SignInAgain(project.key)
        answer = _kept(gateway, project, answer, found[0][project.key] if found else None)
    if found is not None:
        decisions, checked = found
        decisions[project.key] = answer
        save(login, kind, decisions, checked)
    memo = getattr(request, _MEMO, None)
    if memo is not None:
        memo[project.key] = answer if granted else _noted(request, project, answer)
    return granted or _noted(request, project, answer)


def needs_sign_in(request: HttpRequest, project_key: str) -> bool:
    """Whether a start in the project would raise SignInAgain, so that a page can say so before
    the person fills in a form. Asks GitHub nothing."""
    decision = project_decisions(request).get(project_key)
    if decision is None or decision.granted or not (decision.allowed or decision.sign_in):
        return False
    if _kind(request) != BROWSER or user_token(request, renew=False) is not None:
        return False
    if renewal.held(getattr(request, "session", None)) is not None:
        return False
    return _needs_own_token(get_gateway(), get_registry().project(project_key))


def expire(request: HttpRequest) -> None:
    """Make the request's next page ask GitHub again, keeping what is saved until it answers
    (local mode's simulated outage)."""
    if not request.user.is_authenticated:
        return
    found = saved(request.user.get_username(), _kind(request))
    if found is not None:
        save(request.user.get_username(), _kind(request), found[0], 0.0)
    if hasattr(request, _MEMO):
        delattr(request, _MEMO)


def start_projects(request: HttpRequest) -> frozenset[str]:
    """The keys of the projects the signed-in person may start tests in, as last saved. Starting
    and cancelling ask GitHub again (`decide_now`)."""
    return frozenset(key for key, d in project_decisions(request).items() if d.allowed)


# ---------------------------------------------------------------- housekeeping


def refresh(user, gateway: Gateway | None = None) -> bool:
    """Read the person's access again as the App, without their own token, and save it: their
    tokens' answers as they are, and their browser's for every project whose rules the App alone
    answers (a team's always; a repository permission where the App is installed on the
    repository), or that a team or a grant now lets them into. For any other project the browser
    keeps what their sign-in read, and so does whether they are part of a project whose root
    the App is not installed on. A person with no browser answers saved gets none: their next
    page reads them with their own token. Returns False when GitHub could not be reached, and
    then saves nothing."""
    gateway = gateway or get_gateway()
    login = user.get_username()
    granted = granted_decisions(user)
    try:
        app = decide_all(gateway, login, None, granted)
    except GitHubUnavailable:
        return False
    save(login, APP, app)
    found = saved(login, BROWSER)
    if found is None:
        return True
    old = found[0]
    registry = get_registry()
    browser = {k: _kept(gateway, registry.project(k), answer, old[k]) for k, answer in app.items()}
    save(login, BROWSER, browser)
    return True


def refresh_everyone() -> str:
    """The housekeeping step: read everyone's access again who has signed in, or has answers
    saved."""
    from django.db.models import Q

    from housekeeping.models import AccessDecision

    logins = set(AccessDecision.objects.values_list("login", flat=True).distinct())
    users = (
        get_user_model()
        .objects.filter(is_active=True)
        .filter(Q(last_login__isnull=False) | Q(username__in=logins))
    )
    people = failed = 0
    gateway = get_gateway()
    for user in users:
        people += 1
        if not refresh(user, gateway):
            failed += 1
    note = f", {failed} not reached (GitHub unavailable)" if failed else ""
    return f"{people} people checked{note}"
