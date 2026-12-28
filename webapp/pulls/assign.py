"""Changing who a pull request is assigned to (`change`, which the API and the MCP server use too:
api.writes), and the form behind "Change" on the side rail's Assignees card.

The bot App makes the change (github.assigner), and it can on any repository it is installed on.
So a person may change here only what GitHub would let them change there: they need triage access
or more to the pull request's own repository, asked of GitHub when the form opens and again when
it is sent. Being allowed to start a project's tests does not count.

The form sends who was assigned when it was drawn along with who should be, and only the
difference is asked of GitHub, so someone assigned meanwhile is not taken off."""

import re
from collections.abc import Collection
from dataclasses import dataclass

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from accounts.access import APP_ONLY_NOTE, app_reads, user_token
from github import GitHubError, GitHubUnavailable, assigner, get_gateway
from github.assigner import MOST
from github.gateway import at_least
from osaid_review import caching
from osaid_review.localmode import OFFLINE
from runs.flow import via_token
from runs.models import AuditEvent

from . import lookup, sync
from .models import PullRequest
from .pr_views import (
    TABS,
    _context_project,
    _fragment_url,
    _unavailable,
    base_context,
    follows_renames,
    tab_url,
)
from .prdata import PullData

NEEDED = "triage"  # what GitHub asks of someone who assigns a pull request
OFFERED_SECONDS = 600  # who a repository's pull requests can be assigned to seldom changes
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")

NOT_AVAILABLE = (
    "Assignees cannot be changed here for {repo}: osaid-review's bot GitHub App is not installed "
    "on it. Change them on GitHub."
)
NO_ACCESS = "Changing assignees needs triage or write access to {repo} on GitHub."
SIGN_IN = (
    "Sign in with GitHub again to change assignees: GitHub no longer accepts your last sign-in."
)
UNREAD = "GitHub could not be reached just now, so nothing was changed. Try again in a moment."
UNCONFIRMED = "GitHub could not be reached to check your access. Try again in a moment."
TOO_MANY = f"GitHub takes at most {MOST} assignees on a pull request."


@dataclass(frozen=True)
class Outcome:
    """What came of a change: nothing in `problem` when it was made (or there was nothing to
    change), else why not and the status that says so. `sign_in` when signing in with GitHub again
    would settle it."""

    problem: str = ""
    status: int = 200
    sign_in: bool = False


def refusal(request: HttpRequest, pr: PullRequest) -> Outcome | None:
    """Why this person cannot change the assignees, asked of GitHub now; None when they can."""
    repo, gateway = pr.repo, get_gateway()
    if not assigner.available(repo):
        return Outcome(NOT_AVAILABLE.format(repo=repo), 409)
    # Where the App cannot say what someone may do in the repository, only their own token can
    own = not app_reads(gateway, repo)
    try:
        token = user_token(request, renew=own)
        level = gateway.repo_permission(repo, request.user.get_username(), token)
    except GitHubError:
        return Outcome(UNCONFIRMED, 503)
    if at_least(level, NEEDED):
        return None
    if own and token is None:
        if via_token(request) is None:
            return Outcome(SIGN_IN, 403, sign_in=True)
        return Outcome(f"{NO_ACCESS.format(repo=repo)} {APP_ONLY_NOTE.format(repo=repo)}", 403)
    return Outcome(NO_ACCESS.format(repo=repo), 403)


def change(
    request: HttpRequest, pr: PullRequest, *, add: Collection[str], remove: Collection[str]
) -> Outcome:
    """Assign `pr` to `add` as well and no longer to `remove`, if the person may: the form, the API
    and the MCP tool all come here. Who it is assigned to is read from GitHub first, so only what
    differs is asked for; `pr` is left as GitHub has it afterwards."""
    refused = refusal(request, pr)
    if refused is not None:
        _audit(request, pr, refused.problem, made=False)
        return refused
    try:
        sync.store_pull(get_gateway().get_pull(pr.repo, pr.number), asked=pr.repo)
    except GitHubError:
        return Outcome(UNREAD, 503)
    pr.refresh_from_db()
    now = {name.lower() for name in pr.assignees}
    adding = {name.lower(): name for name in add if _LOGIN.fullmatch(name)}
    adding = [name for key, name in adding.items() if key not in now]
    gone = {name.lower() for name in remove}
    removing = [name for name in pr.assignees if name.lower() in gone]
    if not adding and not removing:
        return Outcome()
    if len(now) + len(adding) - len(removing) > MOST:
        return Outcome(TOO_MANY, 400)
    done = assigner.change(pr.repo, pr.number, add=adding, remove=removing)
    if done.assignees is not None:
        pr.assignees = list(done.assignees)
        PullRequest.objects.filter(pk=pr.pk).update(assignees=pr.assignees)
    said = [f"add {', '.join(adding)}"] if adding else []
    said += [f"remove {', '.join(removing)}"] if removing else []
    said += [done.error] if done.error else []
    _audit(request, pr, "; ".join(said), made=done.assignees is not None)
    return Outcome(done.error, 502) if done.error else Outcome()


def _audit(request: HttpRequest, pr: PullRequest, detail: str, *, made: bool) -> None:
    AuditEvent.objects.create(
        action=AuditEvent.ASSIGN if made else AuditEvent.ASSIGN_REFUSED,
        login=request.user.get_username(),
        pull=pr,
        repo=pr.repo,
        number=pr.number,
        detail=detail,
        via_token=via_token(request),
    )


def _assignable(repo: str) -> list[str]:
    """The repository's people as GitHub lists them, kept a while; none when it cannot say."""
    keep = getattr(settings, "LOCAL_MODE", None) != OFFLINE
    key = caching.key("assignable", repo.lower())
    found = caching.get(key) if keep else None
    if found is None:
        try:
            found = get_gateway().assignable(repo)
        except GitHubError:
            return []
        if keep:
            caching.set(key, found, OFFERED_SECONDS)
    return found


def _offered(pr: PullRequest, login: str) -> list[tuple[str, bool]]:
    """(login, assigned now) of everyone the form offers: those assigned, the person, the author,
    the repository's people and those who took part, whom GitHub takes too."""
    assigned = {name.lower() for name in pr.assignees}
    took_part = [entry[0] for entry in pr.people or [] if entry]
    others = [login, pr.author_login, *_assignable(pr.repo), *took_part]
    names = {name.lower(): name for name in pr.assignees}
    for name in others:
        if isinstance(name, str) and _LOGIN.fullmatch(name):
            names.setdefault(name.lower(), name)
    return [(names[key], key in assigned) for key in sorted(names)]


def _sent(request: HttpRequest) -> dict[str, list[str]]:
    """What the form asks for: who to add and who to remove, from who should be assigned and who
    was when it was drawn."""
    login = request.user.get_username()
    chosen = {name.lower(): name for name in request.POST.getlist("assignees")}
    if request.POST.get("me"):
        chosen.setdefault(login.lower(), login)
    was = {name.lower(): name for name in request.POST.getlist("was")}
    return {
        "add": [name for key, name in chosen.items() if key not in was],
        "remove": [name for key, name in was.items() if key not in chosen],
    }


@require_http_methods(["GET", "HEAD", "POST"])
@follows_renames
def assignees(request: HttpRequest, owner: str, repo: str, number: str) -> HttpResponse:
    """The form, on a page of its own or (?part=1) alone, for app.js to open in the card. Sent,
    it goes back to the tab it was opened from (?tab=), or says here what went wrong."""
    try:
        resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), follow_renames=True)
    except GitHubUnavailable:
        return _unavailable(request)
    project = _context_project(request, resolution)
    tab = request.GET.get("tab", "")
    tab = tab if tab in {key for key, _, _ in TABS} else "overview"
    back = tab_url(pr, tab, project)
    if request.method == "POST":
        outcome = change(request, pr, **_sent(request))
        if not outcome.problem:
            return HttpResponseRedirect(back)
        editable = outcome.status in (400, 502)  # who to assign can be put right in the form
        status = outcome.status
    else:
        refused = refusal(request, pr)
        editable, status = refused is None, 200
        outcome = refused or Outcome()
    login = request.user.get_username()
    context = {
        "pr": pr,
        "problem": outcome.problem,
        "sign_in": outcome.sign_in,
        "offered": _offered(pr, login) if editable else [],
        "mine": login.lower() in {name.lower() for name in pr.assignees},
        "form_url": _fragment_url(pr, "assignees/", {"tab": tab, "project": project}),
        "assign_back": back,
    }
    if request.method != "POST" and request.GET.get("part"):
        return render(request, "pulls/_assign_form.html", context)
    context = {**base_context(request, pr, resolution, PullData(pr), "overview"), **context}
    return render(request, "pulls/pr_assignees.html", context, status=status)
