"""GitHub's own addresses, answered here: swap github.com for this server's name in a pull
request's or a repository's address and land on the same thing in the app.

    /<owner>/<repo>/pull/<n>                 the pull request's page (pulls.urls "pull")
    /<owner>/<repo>/pull/<n>/files           its Files tab (also GitHub's newer /changes)
    /<owner>/<repo>/pull/<n>/commits         its Commits tab
    /<owner>/<repo>/pull/<n>/commits/<sha>   that commit, in the pull request
    /<owner>/<repo>/pull/<n>/checks          its Checks tab
    /<owner>/<repo>/pulls                    every project's list, narrowed to the repository
    /<owner>/<repo>                          the same

Each is a redirect to the app's own address. A pull request is opened the way a pasted link is
(pulls.views._open_by_link: a fork through its nearest listed ancestor, saved on first sight),
so the two cannot disagree. One that cannot be opened here gets the reason the search box
gives, as a 404 with a link to the same address on GitHub (503 when GitHub cannot be asked).

The patterns come last in the root urls.py, so every route of the app's own wins, and they
never take a first segment the app uses (RESERVED): /runs/5/pull/1 is the 404 it always was,
and /runs/5 still gets its trailing slash added. tests/test_github_paths.py fails when a new
top-level route is not in RESERVED.
"""

import re

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.utils.encoding import escape_uri_path
from django.views.decorators.http import require_safe

from github import GitHubUnavailable, get_gateway
from registry import describe, get_registry

from . import listing
from .listing import Filters
from .membership import listings_for
from .views import OpenError, _open_by_link

# First path segments the app uses, or may: its own routes (checked against the resolver by
# the tests), the API, token and MCP sign-in routes of the work in progress, and the names a
# Django site is commonly asked for. Compared without regard to case.
RESERVED = frozenset(
    {
        ".well-known",
        "accounts",
        "admin",
        "all",
        "api",
        "authorize",
        "favicon.ico",
        "g",
        "healthz",
        "local",
        "login",
        "logout",
        "mcp",
        "media",
        "metrics",
        "mine",
        "oauth",
        "p",
        "pr",
        "public",
        "robots.txt",
        "runs",
        "search",
        "static",
        "strategies",
        "tabs",
        "token",
        "tokens",
        "webhooks",
    }
)

# GitHub's names: an account is letters, digits and single hyphens, at most 39 characters, not
# starting with a hyphen; a repository is letters, digits, ".", "-" and "_", at most 100, and
# not "." or "..". ASCII only, as pulls.views.PULL_LINK takes them.
_NOT_RESERVED = "(?!(?i:" + "|".join(re.escape(name) for name in sorted(RESERVED)) + ")/)"
OWNER = _NOT_RESERVED + r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))"
REPO = r"(?P<repo>(?!\.\.?/)[A-Za-z0-9._-]{1,100})"
NUMBER = r"(?P<number>[0-9]{1,9})"

SHA = re.compile(r"[0-9a-fA-F]{7,40}", re.ASCII)
# GitHub's pull request tabs, and the app's tab for each (the overview for any other)
TABS = {"files": "files/", "changes": "files/", "commits": "commits/", "checks": "checks/"}


def tab_for(rest: str) -> str:
    """The app's tab, relative to a pull request's page, for what follows /pull/<n> on GitHub."""
    parts = [part for part in rest.split("/") if part]
    if not parts:
        return ""
    if parts[0] == "commits" and len(parts) >= 2 and SHA.fullmatch(parts[1]):
        return f"commits/{parts[1].lower()}/"
    return TABS.get(parts[0], "")


def _github_url(request: HttpRequest) -> str:
    """The same address on GitHub. Only a path the patterns above matched gets here: ASCII
    names, digits and GitHub's tab words."""
    return "https://github.com" + escape_uri_path(request.path.rstrip("/"))


def _refused(request: HttpRequest, error: OpenError, *, title: str) -> HttpResponse:
    if error.kind == "unavailable":
        return render(request, "pulls/unavailable.html", {"title": title}, status=503)
    return render(
        request,
        "pulls/github_path.html",
        {
            "title": title,
            "error": error,
            "github_url": _github_url(request),
            "install_url": describe.install_url(),
        },
        status=404,
    )


@require_safe
def pull(request: HttpRequest, owner: str, repo: str, number: str, rest: str = "") -> HttpResponse:
    """A pull request's address on GitHub, or one of its tabs: the app's page for it."""
    outcome = _open_by_link(request, f"https://github.com/{owner}/{repo}/pull/{int(number)}")
    if isinstance(outcome, OpenError):
        return _refused(request, outcome, title="Pull request")
    return HttpResponseRedirect(outcome.url + tab_for(rest or ""))


# GitHub's list search (?q=is:pr is:open author:@me draft:false sort:updated-asc): the words the
# app's list filters can say. Any other word is left out: the list shows open pull requests.
def _filters_from(query: QueryDict, login: str) -> dict[str, str]:
    kept = {
        key: query[key]
        for key in ("mine", "needs", "hide_drafts", "branches", "sort", "dir", "group")
        if key in query
    }
    for word in query.get("q", "").split():
        key, _, value = word.lower().partition(":")
        if key == "author" and value in ("@me", login.lower()) and login:
            kept["mine"] = "1"
        elif key == "draft" and value == "false":
            kept["hide_drafts"] = "1"
        elif key == "sort" and value.removesuffix("-asc").removesuffix("-desc") in (
            "updated",
            "created",
        ):
            kept["sort"], _, direction = value.partition("-")
            kept.pop("dir", None)
            if direction == "asc":
                kept["dir"] = "asc"
    return kept


@require_safe
def pulls(request: HttpRequest, owner: str, repo: str) -> HttpResponse:
    """A repository's pull requests (or the repository) on GitHub: every project's list,
    narrowed to it."""
    registry = get_registry()
    try:
        # As the person may see them: a repository they may not see is listed by no project
        listings = listings_for(request, registry, get_gateway())
    except GitHubUnavailable:
        return render(request, "pulls/unavailable.html", {"title": "Pull requests"}, status=503)
    shown = listing.shown_repos(registry.projects, listings, Filters(repo=f"{owner}/{repo}"))
    if not shown:
        error = OpenError(
            "not_listed",
            f"No project here lists {owner}/{repo}, so there is no list of its pull requests "
            "here. A pull request in it may still open from its own address.",
        )
        return _refused(request, error, title="Pull requests")
    query = QueryDict(mutable=True)
    query["repo"] = shown[0]  # the name the app has for it, in GitHub's case
    query.update(_filters_from(request.GET, request.user.get_username()))
    return HttpResponseRedirect(f"/all/?{query.urlencode()}")
