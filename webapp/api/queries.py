"""What the reads read: one function for each list and each object, with its filters. The API's
viewsets and the MCP server's tools (mcp.tools) both ask here, so they list and refuse alike.

`params` is any mapping of filter names to strings (a query string, or a tool's arguments made
strings). A filter with a value it does not know raises DRF's ValidationError naming it.
GitHubUnavailable passes through from the access check (`decisions`), the only read of GitHub
that can fail a read. A run that is shown is brought up to date as its page brings it (`follow_run`
and `follow_runs`): its driver is asked when the saved answer is stale, and one that cannot be
reached leaves the saved state as it was.
"""

from collections.abc import Mapping
from typing import Any

from django.db.models import Q, QuerySet
from django.db.models.functions import Lower
from django.http import Http404, HttpRequest
from rest_framework.exceptions import ValidationError

from accounts import repo_access
from accounts.access import project_decisions
from autofill import runner as autofill_runner
from autofill.models import STATUSES, Autofill
from hometabs.store import repo_rules, yours_choices, yours_repo_rules
from pulls import discovery
from pulls import listing as pull_listing
from pulls.membership import Listings, listings_for
from pulls.models import PullRequest
from registry import get_registry
from runs import listing
from runs import sync as run_sync
from runs.models import TestRun

from . import serializers

TRUE = ("1", "true", "yes")
FALSE = ("0", "false", "no")


def decisions(request: HttpRequest) -> dict:
    """The person's access decision for every project they may see (accounts.access,
    accounts.repo_access)."""
    hidden = repo_access.for_request(request).hidden_projects()
    return {key: d for key, d in project_decisions(request).items() if key not in hidden}


def flag(params: Mapping[str, Any], name: str) -> bool | None:
    value = str(params.get(name, "") or "").lower()
    if value in TRUE:
        return True
    if value in FALSE:
        return False
    if value:
        raise ValidationError({name: "Use true or false."})
    return None


def number(params: Mapping[str, Any], name: str) -> int | None:
    value = str(params.get(name, "") or "")
    if not value:
        return None
    if not value.isdigit():
        raise ValidationError({name: "A whole number."})
    return int(value)


def project_repos(projects) -> set[str]:
    """The lower-case names of every repository the projects list, as discovery saved them."""
    return {entry.repo.lower() for p in projects for entry in discovery.project_repos(p)}


def project_scope(projects, all_branches: bool, only=None, listings=None) -> Q:
    """The saved pull requests the projects show: those of their repositories, and for a
    repository a project follows on a branch (a submodule's `branch =`), only into that branch
    unless `all_branches`. `only` narrows projects to some repositories (pulls.listing.Only)."""
    listings = listings or Listings.load(get_registry())
    scope = Q(pk__in=[])
    for project in projects:
        for entry in pull_listing.repos_of(project, listings):
            if only and project.key in only and entry.repo.lower() not in only[project.key]:
                continue
            part = Q(repo_lower=entry.repo.lower())
            if entry.branches and not all_branches:
                part &= Q(base_ref__in=entry.branches)
            scope |= part
    return scope


# ---------------------------------------------------------------- pull requests


def visible_pulls() -> QuerySet[PullRequest]:
    """Pull requests as saved: those of every readable repository a project lists, and those
    opened by link in a fork of one. None of a repository or project the person behind the
    request may not see (accounts.repo_access)."""
    viewer = repo_access.current()
    listed = project_repos(viewer.visible_projects())
    found = (
        PullRequest.objects.select_related("repository")
        .annotate(repo_lower=Lower("repository__full_name"))
        .filter(repository__readable=True)
        .filter(Q(repo_lower__in=listed) | ~Q(repository__memberships=[]))
    )
    return viewer.visible(found, repository="repository")


def pulls(params: Mapping[str, Any], request: HttpRequest) -> QuerySet[PullRequest]:
    """Filters: `project`, `scope` (all or yours), `repo`, `number`, `state` (open, the
    default; closed; all), `author`, `assignee` (a login, @me or @none), `draft`, `all_branches`.
    Newest update first. `project` and `scope=yours` list the repositories the person's tabs do
    (their Repos choices). A project's submodule that follows a branch shows only the pull requests
    into it, unless `all_branches` (as the lists' "Show all branches"; it matters only with
    `project` or `scope=yours`)."""
    found = visible_pulls()
    registry = get_registry()
    all_branches = bool(flag(params, "all_branches"))
    key = params.get("project", "")
    if key:
        try:
            if repo_access.current().project_hidden(key):
                raise KeyError(key)
            project = registry.project(key)
        except KeyError:
            raise ValidationError({"project": "No such project."}) from None
        listings = listings_for(request, registry)
        rule = repo_rules(getattr(request, "user", None)).get(key)
        shown, only = pull_listing.adjusted([project], listings, None, rule)
        found = found.filter(project_scope(shown, all_branches, only, listings))
    scope = params.get("scope", "all") or "all"
    if scope == "yours":
        hidden = repo_access.for_request(request).hidden_projects()
        yours = [
            p
            for p in pull_listing.your_projects(
                registry,
                decisions(request),
                request.user.get_username(),
                choices=yours_choices(request.user),
            )
            if p.key not in hidden
        ]
        listings = listings_for(request, registry)
        yours, only = pull_listing.adjusted_each(yours, listings, yours_repo_rules(request.user))
        found = found.filter(project_scope(yours, all_branches, only, listings))
    elif scope != "all":
        raise ValidationError({"scope": "all or yours."})
    if params.get("repo"):
        found = found.filter(repo_lower=str(params["repo"]).lower())
    wanted = number(params, "number")
    if wanted is not None:
        found = found.filter(number=wanted)
    state = params.get("state", "open") or "open"
    if state in ("open", "closed"):
        found = found.filter(state=state)
    elif state != "all":
        raise ValidationError({"state": "open, closed or all."})
    if params.get("author"):
        found = found.filter(author_login__iexact=params["author"])
    assignee = str(params.get("assignee") or "").strip()
    if assignee:
        login = request.user.get_username()
        found = found.filter(
            pk__in=[
                pk
                for pk, names in found.values_list("pk", "assignees")
                if pull_listing.assigned(names, assignee, login)
            ]
        )
    draft = flag(params, "draft")
    if draft is not None:
        found = found.filter(draft=draft)
    return found.order_by("-updated_at", "-id")


def pull(pk: int) -> PullRequest:
    found = visible_pulls().filter(pk=pk).first()
    if found is None:
        raise Http404("No such pull request.")
    return found


# ---------------------------------------------------------------- runs


def all_runs() -> QuerySet[TestRun]:
    """Every run the person behind the request may see (accounts.repo_access)."""
    return repo_access.current().visible(
        TestRun.objects.select_related("pull__repository"),
        repository="pull__repository",
        project="project_key",
        name="repo",
        strategy="strategy_key",
    )


def runs(params: Mapping[str, Any], user) -> QuerySet[TestRun]:
    """Every run, as the Runs page lists them. Filters: `who=mine`, `project` (a key, or
    key/strategy), `state`, `pull`, `repo`, `number`."""
    state = params.get("state", "any") or "any"
    if state not in dict(listing.STATE_CHOICES):
        raise ValidationError({"state": "any, active, finished, failed or cancelled."})
    query = {key: str(params.get(key) or "") for key in ("who", "project")} | {"state": state}
    found = listing.apply(all_runs(), listing.Filters.from_query(query), user)
    wanted = number(params, "pull")
    if wanted is not None:
        found = found.filter(pull_id=wanted)
    if params.get("repo"):
        found = found.filter(repo__iexact=params["repo"])
    wanted = number(params, "number")
    if wanted is not None:
        found = found.filter(number=wanted)
    return found


def run(pk: int) -> TestRun:
    found = all_runs().filter(pk=pk).first()
    if found is None:
        raise Http404("No such run.")
    return found


def follow_run(run: TestRun) -> TestRun:
    """Bring one run up to date as its page does: its driver is asked if the saved answer is
    older than RUN_SYNC_SECONDS (where the background sync runs, it rarely is)."""
    run_sync.follow(run)
    return run


def follow_runs(rows, request: HttpRequest | None = None) -> None:
    """Bring a page of runs up to date as the Runs page does: the active ones whose saved answer
    is older than RUN_LIST_SYNC_SECONDS, RUN_LIST_SYNC_MAX of them at most."""
    run_sync.follow_active(list(rows), request)


# ---------------------------------------------------------------- autofills


def own_autofills(user) -> QuerySet[Autofill]:
    """The person's own: nobody else's is ever found, as on their pages."""
    found = Autofill.objects.select_related("pull__repository").filter(requested_by_id=user.pk)
    return repo_access.current().visible(
        found,
        repository="pull__repository",
        project="project_key",
        name="repo",
        strategy="strategy_key",
    )


def autofills(params: Mapping[str, Any], user) -> QuerySet[Autofill]:
    """Filters: `pull`, `status`. Newest first."""
    found = own_autofills(user)
    wanted = number(params, "pull")
    if wanted is not None:
        found = found.filter(pull_id=wanted)
    status = params.get("status", "") or ""
    if status:
        if status not in STATUSES:
            raise ValidationError({"status": ", ".join(STATUSES)})
        found = found.filter(status=status)
    return found


def autofill(pk: int, user) -> Autofill:
    found = own_autofills(user).filter(pk=pk).first()
    if found is None:
        raise Http404("No such autofill.")
    autofill_runner.expire_if_stale(found)  # as its page does: one whose process died
    return found


# ---------------------------------------------------------------- projects and you


def _repos_shown(viewer, project) -> list:
    return [e for e in discovery.project_repos(project) if not viewer.name_hidden(e.repo)]


def projects(request: HttpRequest) -> list[dict]:
    found = decisions(request)
    viewer = repo_access.for_request(request)
    return [
        serializers.project_data(p, _repos_shown(viewer, p), found.get(p.key))
        for p in viewer.visible_projects()
    ]


def project(key: str, request: HttpRequest) -> dict:
    viewer = repo_access.for_request(request)
    try:
        if viewer.project_hidden(key):
            raise KeyError(key)
        chosen = get_registry().project(key)
    except KeyError:
        raise Http404("No such project.") from None
    return serializers.project_data(
        chosen, _repos_shown(viewer, chosen), decisions(request).get(chosen.key)
    )


def me(request: HttpRequest) -> dict:
    return {
        "login": request.user.get_username(),
        "projects": {
            key: serializers.decision_data(decision) for key, decision in decisions(request).items()
        },
    }
