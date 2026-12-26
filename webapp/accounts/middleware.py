from collections.abc import Callable
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render

from github import GitHubUnavailable
from mcp.where import MCP_PATH, resource, resource_metadata
from osaid_review.localmode import AUTO_SIGN_IN_MODES
from tokens import auth as token_auth
from tokens import issue as token_issue
from tokens.oauth import SCOPES_SUPPORTED

from . import recheck
from .access import project_decisions
from .paths import API_PREFIX, SIGN_IN_PREFIX, is_always_open

MCP_SIGN_IN = "Connect this MCP client to osaid-review: sign in with GitHub when it asks."

# What the gate says under /api/, in the shape the API's own errors have
API_SIGN_IN = (
    "Sign in to osaid-review with GitHub first, or send an API token "
    "(Authorization: Bearer osr_...)."
)
API_DENIED = "Access denied. osaid-review is limited to developers of its projects."
API_UNAVAILABLE = "Could not verify your access with GitHub. Try again later."


def _api_refusal(detail: str, code: str, status: int, challenge: str = "") -> JsonResponse:
    response = JsonResponse({"detail": detail, "code": code}, status=status)
    response["Cache-Control"] = "private, no-store"
    if challenge:
        response["WWW-Authenticate"] = challenge
    return response


def _to_sign_in(request: HttpRequest, api: bool) -> HttpResponse:
    if api:
        return _api_refusal(API_SIGN_IN, "not_authenticated", 401, token_auth.REALM)
    query = urlencode({"next": request.get_full_path()})
    return HttpResponseRedirect(f"{settings.LOGIN_URL}?{query}")


class GateMiddleware:
    """Lets in only people with access to at least one project.

    Every path but the open ones (accounts.paths) and /accounts/ needs a signed-in person whose
    access, as saved at sign-in or by housekeeping (accounts.access), lets them into a project.
    Someone who passes no project's rule is signed out and refused, or sent to sign in again when
    only that can tell whether they pass one (accounts.access). If GitHub has to be asked and
    cannot be reached nobody is let in on a first check and nobody is removed: the person sees an
    error and keeps what they had.

    Under /api/ a request may instead carry an API token (tokens.auth), which makes it its owner's
    for every check here and after, and the answers are JSON: 401 with the code
    "not_authenticated" for nobody signed in (rather than a redirect to the sign-in page) and
    "invalid_token" for a token that is unknown, revoked or expired; 403 "access_denied" for a
    refusal; and 503 "github_unavailable" for an outage.

    /mcp takes an MCP access token (tokens.oauth), issued for that endpoint, and nothing else:
    not a personal API token, and not the browser's session, whose cookie a page elsewhere could
    make a browser send. Without one it is a 401 whose challenge names the resource metadata, so
    an MCP client can find where to sign in (RFC 9728).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if is_always_open(request.path) or request.path.startswith(SIGN_IN_PREFIX):
            return self.get_response(request)
        mcp = request.path == MCP_PATH
        api = request.path.startswith(API_PREFIX) or mcp
        token = None
        if mcp:
            # an MCP access token and nothing else: never the browser's session
            challenge = (
                f'Bearer resource_metadata="{resource_metadata(request)}", '
                f'scope="{" ".join(SCOPES_SUPPORTED)}"'
            )
            try:
                token = token_auth.resolve_mcp(request, resource(request))
            except token_issue.Refused as refused:
                bad = f'{challenge}, error="invalid_token"'
                return _api_refusal(refused.message, "invalid_token", 401, bad)
            if token is None:
                return _api_refusal(MCP_SIGN_IN, "not_authenticated", 401, challenge)
        elif api:
            try:
                token = token_auth.resolve(request)
            except token_issue.Refused as refused:
                challenge = f'{token_auth.REALM}, error="invalid_token"'
                return _api_refusal(refused.message, "invalid_token", 401, challenge)
        if not request.user.is_authenticated:
            return _to_sign_in(request, api)
        try:
            decisions = project_decisions(request)
        except GitHubUnavailable:
            if api:
                return _api_refusal(API_UNAVAILABLE, "github_unavailable", 503)
            return render(request, "accounts/unavailable.html", {"title": "Sign-in"}, status=503)
        if not any(d.allowed for d in decisions.values()):
            if settings.LOCAL_MODE not in AUTO_SIGN_IN_MODES and token is None:
                logout(request)
                if any(d.sign_in for d in decisions.values()):
                    return _to_sign_in(request, api)  # not a no: a new sign-in can say
            # With automatic sign-in the selected person stays signed in, so the refusal
            # persists and the footer can switch to someone else. A token stays as it is: it
            # is let in again once its owner passes a rule.
            if api:
                return _api_refusal(API_DENIED, "access_denied", 403)
            return render(request, "accounts/denied.html", {"title": "Access denied"}, status=403)
        if token is None:
            recheck.start_if_due(request)
        return self.get_response(request)


class RepoAccessMiddleware:
    """Answers 404 for any page of something the person may not see (accounts.repo_access),
    before its view runs: a pull request address (pr/<owner>/<repo>/...) in a hidden repository,
    a test run, autofill or agentic review of one, or a hidden project's page. The 404 is the
    one a repository that does not exist gets, so nothing tells the two apart.

    It goes by the address's own parts, so a page added later under one of these addresses is
    covered without asking. The GitHub-shaped addresses (pulls.github_paths) are left to their
    views, which answer a hidden repository with the page a repository osaid-review does not
    know gets."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from . import repo_access

        with repo_access.viewing(request):
            return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not view_kwargs or getattr(view_func, "__module__", "") == "pulls.github_paths":
            return None
        from django.http import Http404

        from . import repo_access

        viewer = repo_access.for_request(request)
        if viewer.everything:
            return None
        owner, repo = view_kwargs.get("owner"), view_kwargs.get("repo")
        if owner and repo and viewer.name_hidden(f"{owner}/{repo}", check_unsaved=True):
            raise Http404("No such pull request.")
        key = view_kwargs.get("key")
        if key and viewer.project_hidden(key):
            raise Http404("No such project.")
        if view_kwargs.get("run_id") is not None and _run_hidden(viewer, view_kwargs["run_id"]):
            raise Http404("No such run.")
        if view_kwargs.get("autofill_id") is not None and _hidden_record(
            viewer, "autofill.Autofill", view_kwargs["autofill_id"]
        ):
            raise Http404("No such autofill.")
        if view_kwargs.get("review_id") is not None and _hidden_record(
            viewer, "reviews.AgenticReview", view_kwargs["review_id"]
        ):
            raise Http404("No such review.")
        return None


def _hidden_record(viewer, model: str, pk) -> bool:
    """Whether a run, autofill or review is of a repository, project or strategy the person may
    not see. One that does not exist is left to its view's own 404."""
    from django.apps import apps as django_apps

    found = django_apps.get_model(model)
    fields = ["pull__repository_id", "repo", "project_key"]
    has_strategy = any(f.name == "strategy_key" for f in found._meta.get_fields())
    if has_strategy:
        fields.append("strategy_key")
    row = found.objects.filter(pk=pk).values(*fields).first()
    if row is None:
        return False
    return (
        row["pull__repository_id"] in viewer.hidden_repo_ids()
        or viewer.name_hidden(row["repo"], check_unsaved=True)
        or viewer.project_hidden(row["project_key"])
        or (has_strategy and viewer.strategy_hidden(row["project_key"], row["strategy_key"]))
    )


def _run_hidden(viewer, run_id) -> bool:
    return _hidden_record(viewer, "runs.TestRun", run_id)
