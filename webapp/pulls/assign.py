"""Changing who a pull request is assigned to: the form behind "Change" on the side rail's
Assignees card, and what it sends.

The bot App makes the change (github.assigner), and it can on any repository it is installed on.
So a person may change here only what GitHub would let them change there: they need triage access
or more to the pull request's own repository, asked of GitHub when the form opens and again when
it is sent. Being allowed to start a project's tests does not count.

The form sends who was assigned when it was drawn along with who should be, and only the
difference is asked of GitHub, so someone assigned meanwhile is not taken off."""

import re

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from accounts.access import user_token
from github import GitHubError, GitHubUnavailable, assigner, get_gateway
from github.gateway import at_least
from osaid_review import caching
from osaid_review.localmode import OFFLINE
from runs.models import AuditEvent

from . import lookup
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
UNCONFIRMED = "GitHub could not be reached to check your access. Try again in a moment."
TOO_MANY = f"GitHub takes at most {assigner.MOST} assignees on a pull request."


def _refusal(request: HttpRequest, pr: PullRequest) -> tuple[str, int]:
    """Why this person cannot change the assignees, and the status that says so; ("", 200) when
    they can."""
    if not assigner.available(pr.repo):
        return NOT_AVAILABLE.format(repo=pr.repo), 409
    try:
        level = get_gateway().repo_permission(
            pr.repo, request.user.get_username(), user_token(request)
        )
    except GitHubError:
        return UNCONFIRMED, 503
    return ("", 200) if at_least(level, NEEDED) else (NO_ACCESS.format(repo=pr.repo), 403)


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


def _change(request: HttpRequest, pr: PullRequest) -> tuple[str, int]:
    """Do what the form asks. Returns what went wrong and its status, ("", 200) for nothing."""
    login = request.user.get_username()
    chosen = {name.lower(): name for name in request.POST.getlist("assignees")}
    if request.POST.get("me"):
        chosen.setdefault(login.lower(), login)
    was = {name.lower() for name in request.POST.getlist("was")}
    now = {name.lower() for name in pr.assignees}
    add = [
        name
        for key, name in chosen.items()
        if key not in was and key not in now and _LOGIN.fullmatch(name)
    ]
    remove = [name for name in pr.assignees if name.lower() in was and name.lower() not in chosen]
    if not add and not remove:
        return "", 200
    if len(now) + len(add) - len(remove) > assigner.MOST:
        return TOO_MANY, 400
    done = assigner.change(pr.repo, pr.number, add=add, remove=remove)
    if done.assignees is not None:
        pr.assignees = list(done.assignees)
        PullRequest.objects.filter(pk=pr.pk).update(assignees=pr.assignees)
    asked = [f"add {', '.join(add)}"] if add else []
    asked += [f"remove {', '.join(remove)}"] if remove else []
    _audit(request, pr, "; ".join([*asked, done.error]).rstrip("; "), done.assignees is not None)
    return (done.error, 502) if done.error else ("", 200)


def _audit(request: HttpRequest, pr: PullRequest, detail: str, made: bool) -> None:
    AuditEvent.objects.create(
        action=AuditEvent.ASSIGN if made else AuditEvent.ASSIGN_REFUSED,
        login=request.user.get_username(),
        pull=pr,
        repo=pr.repo,
        number=pr.number,
        detail=detail,
    )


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
    refused, status = _refusal(request, pr)
    problem = refused
    if request.method == "POST":
        if refused:
            _audit(request, pr, refused, made=False)
        else:
            problem, status = _change(request, pr)
            if not problem:
                return HttpResponseRedirect(back)
    else:
        status = 200
    login = request.user.get_username()
    context = {
        "pr": pr,
        "problem": problem,
        "offered": [] if refused else _offered(pr, login),
        "mine": login.lower() in {name.lower() for name in pr.assignees},
        "form_url": _fragment_url(pr, "assignees/", {"tab": tab, "project": project}),
        "assign_back": back,
    }
    if request.method != "POST" and request.GET.get("part"):
        return render(request, "pulls/_assign_form.html", context)
    context = {**base_context(request, pr, resolution, PullData(pr), "overview"), **context}
    return render(request, "pulls/pr_assignees.html", context, status=status)
