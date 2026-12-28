"""What the API does, as the pages' buttons do it: ask for an autofill, look before starting a test
(the confirm step), start one, stop one, refresh a list, and change who a pull request is assigned
to. Each goes through the same function as its page (autofill.ask, runs.flow,
pulls.sync.press_refresh, pulls.assign), so the API can do nothing the page would refuse that
person.

Each action is a function of the request and its checked body that answers (status, data): the
API's endpoints (the DRF wrappers at the end) and the MCP server's tools (mcp.tools) both call
them. A refusal is the page's own sentence as `detail`, with the page's status and a `code`:

    400 refused            the request cannot start anything (a closed pull request, no such
                           strategy, a runner that only gives a command, ...)
    400 invalid_values     the values do not fit the strategy's form (`errors` says which)
    400 confirm_required   a start without "confirm": true
    403 forbidden          the person may not do this (their access, asked of GitHub now)
    403 sign_in_again      a browser session has to sign in with GitHub again to confirm that
    409 duplicate          the same test with the same options is already active (`duplicate`)
    409 ended / cannot_cancel
    409 not_available      the bot App is not installed on the repository, so it cannot assign there
    429 limit              the person's limit (`active_runs` when tests are already running)
    502 not_sent           the backend would not take the request to stop
    502 not_assigned       GitHub did not take all of it (`assignees` says who is assigned now)
    503 github_unavailable GitHub could not be asked, so nothing was done
"""

from django.http import HttpRequest, QueryDict
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from autofill import ask
from github import GitHubUnavailable, get_gateway
from hometabs.store import repo_rules, yours_choices, yours_repo_rules
from publicruns import autocomment
from pulls import listing as pull_listing
from pulls import sync as pull_sync
from pulls.assign import MOST, change
from pulls.membership import listings_for
from pulls.models import PullRequest
from registry import get_registry
from registry.describe import minutes_words
from runs import execution, flow
from runs.forms import FIELD_PREFIX, as_sent
from runs.models import TestRun
from runs.start import command_for

from . import serializers as shapes

UNREACHABLE = "GitHub could not be reached just now, so nothing was done. Try again in a moment."
CONFIRM_REQUIRED = (
    'Starting a test needs "confirm": true: the confirm step\'s Start button. '
    "POST the same body to /api/v1/runs/preview/ first to see what would run."
)
ENDED = "This run has already ended."
REPO = r"^[\w.-]+/[\w.-]+$"
LOGIN = r"^(@me|[A-Za-z0-9][A-Za-z0-9_-]*)$"

Answer = tuple[int, dict]

SIGN_IN_AGAIN = "sign_in_again"
CODES = {
    400: "refused",
    403: "forbidden",
    409: "duplicate",
    429: "limit",
    503: "github_unavailable",
}


def refusal(detail: str, code: str, status: int, **more) -> Answer:
    return status, {"detail": detail, "code": code, **more}


def unreachable(detail: str = UNREACHABLE) -> Answer:
    return refusal(detail, "github_unavailable", 503)


# ---------------------------------------------------------------- bodies


class PullTarget(serializers.Serializer):
    repo = serializers.RegexField(REPO, max_length=200, help_text="owner/name")
    number = serializers.IntegerField(min_value=1)


class AutofillBody(PullTarget):
    project = serializers.CharField(max_length=64)
    strategy = serializers.CharField(max_length=64)


class TestBody(AutofillBody):
    runner = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    values = serializers.DictField(required=False, default=dict)


class StartBody(TestBody):
    confirm = serializers.BooleanField(required=False, default=False)
    outcome = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")


class RefreshBody(serializers.Serializer):
    project = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    scope = serializers.ChoiceField(("all", "yours"), required=False, default="all")
    repo = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class AssignBody(serializers.Serializer):
    """Who to add and who to remove; anyone else assigned stays."""

    add = serializers.ListField(
        child=serializers.RegexField(LOGIN, max_length=100), default=list, max_length=MOST
    )
    remove = serializers.ListField(
        child=serializers.RegexField(LOGIN, max_length=100), default=list, max_length=MOST
    )

    def validate(self, body):
        if not body["add"] and not body["remove"]:
            raise serializers.ValidationError("Say who to add or remove.")
        if {n.lower() for n in body["add"]} & {n.lower() for n in body["remove"]}:
            raise serializers.ValidationError("The same person cannot be added and removed.")
        return body


def checked(shape, data) -> dict:
    """`data` as `shape` takes it; DRF's ValidationError, naming each field, when it does not."""
    found = shape(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _post(body: dict) -> QueryDict:
    """The body as the strategy form's page would POST it: project, strategy, runner, and each
    value under its control's name (bool as "true" or "false"). Values for inputs the form does
    not declare are carried, and the form never reads them, as with the page."""
    post = QueryDict(mutable=True)
    for key in ("project", "strategy", "runner", "outcome"):
        if body.get(key):
            post[key] = str(body[key])
    for name, value in as_sent(body.get("values") or {}).items():
        if value != "false":  # an unticked box sends nothing
            post[name] = value
    return post


def _split(repo: str) -> tuple[str, str]:
    owner, _, name = repo.partition("/")
    return owner, name


# ---------------------------------------------------------------- starting a test


def _refused(outcome: flow.Outcome) -> Answer:
    """A confirm or a start that did not go ahead."""
    if outcome.kind == flow.INVALID:
        errors = {
            name.removeprefix(FIELD_PREFIX): list(messages)
            for name, messages in outcome.form.errors.items()
        }
        return refusal("The values do not fit the form.", "invalid_values", 400, errors=errors)
    if outcome.kind == flow.UNCONFIRMED_PULL:
        return unreachable(flow.UNCONFIRMED)
    refused = outcome.refused
    more = {}
    if refused.duplicate is not None:
        more["duplicate"] = {"id": refused.duplicate.pk, "url": refused.duplicate.path}
    if refused.runs:
        more["active_runs"] = [{"id": run.pk, "url": run.path} for run in refused.runs]
    code = SIGN_IN_AGAIN if refused.sign_in else CODES.get(refused.status, "refused")
    return refusal(refused.message, code, refused.status, **more)


def _summary(outcome: flow.Outcome) -> dict:
    """What the confirm page shows (or, for a runner that starts nothing, the command page)."""
    prepared = outcome.prepared
    pr, strategy, runner, form = prepared.pr, prepared.strategy, prepared.runner, prepared.form
    data = {
        "starts": prepared.starts,
        "pull": shapes.PullBrief(pr).data
        | {"head_sha": pr.head_sha, "head_repo": pr.head_repo, "head_ref": pr.head_ref},
        "project": {"key": prepared.project.key, "name": prepared.project.name},
        "strategy": {"key": strategy.key, "label": strategy.label},
        "runner": shapes.runner_data(runner),
        "options": form.options(),
        "instructions": form.instructions(),
        "values": prepared.values,
    }
    if not prepared.starts:
        data["command"] = command_for(prepared)
        return data
    found = flow.warning(prepared)
    here = execution.runs_here(runner.driver)
    live = execution.runs_for_real()
    data |= {
        "warning": {"title": found[0], "text": found[1]} if found else None,
        "status_comment": autocomment.test_notice(pr, prepared.project.key, strategy.key),
        "takes": f"Usually {minutes_words(*runner.typical_minutes)}."
        if runner.typical_minutes
        else "",
        "real_run_elsewhere": live and not here,
        "runs_here_for_real": live and here,
        "token_account": execution.token_account() if live and not here else None,
        "outcome_choices": [value for value, _ in execution.OUTCOME_CHOICES]
        if execution.offers_outcome()
        else None,
    }
    return data


def do_preview(request: HttpRequest, body: dict) -> Answer:
    """The confirm step: everything the start will check, with the access the session knows,
    and what would run. Starts nothing."""
    owner, name = _split(body["repo"])
    try:
        outcome = flow.confirm(request, owner, name, body["number"], _post(body))
    except GitHubUnavailable:
        return unreachable()
    if outcome.kind in (flow.CONFIRM, flow.COMMAND):
        return 200, _summary(outcome)
    return _refused(outcome)


def do_start(request: HttpRequest, body: dict) -> Answer:
    """The confirm page's Start button: everything checked again from nothing, the pull request
    and the person's access read from GitHub now, then the run. The caller has made sure it is
    a deliberate second act (the API's "confirm": true, the MCP tool's confirm token)."""
    owner, name = _split(body["repo"])
    try:
        outcome = flow.start(request, owner, name, body["number"], _post(body))
    except GitHubUnavailable:
        return unreachable()
    if outcome.kind != flow.STARTED:
        return _refused(outcome)
    return 201, shapes.RunDetailSerializer(outcome.run).data


def do_cancel(request: HttpRequest, run: TestRun) -> Answer:
    done = flow.cancel(request, run)
    if done.ended:
        return refusal(ENDED, "ended", 409, run=shapes.RunDetailSerializer(run).data)
    if not done.ok:
        code = {403: "forbidden", 409: "cannot_cancel", 502: "not_sent"}[done.status]
        return refusal(done.message, SIGN_IN_AGAIN if done.sign_in else code, done.status)
    run.refresh_from_db()
    return 200, shapes.RunDetailSerializer(run).data


# ---------------------------------------------------------------- autofill


def do_autofill(request: HttpRequest, body: dict) -> Answer:
    """The Autofill button. 201 with the new one; 200 with the pending one like it, when there
    is one (the page goes to that one too)."""
    owner, name = _split(body["repo"])
    try:
        asked = ask.ask(request, owner, name, body["number"], body["project"], body["strategy"])
    except GitHubUnavailable:
        return unreachable()
    if asked.outcome == ask.REFUSED:
        code = {403: "forbidden", 429: "limit", 503: "github_unavailable"}[asked.status]
        return refusal(asked.message, code, asked.status)
    data = shapes.AutofillSerializer(asked.autofill).data
    return (201 if asked.outcome == ask.CREATED else 200), data


# ---------------------------------------------------------------- a list's Refresh


def do_refresh(request: HttpRequest, body: dict, decisions: dict) -> Answer:
    """A list's Refresh button: `/` (scope=yours), `/all/`, or `/p/<project>/`, narrowed to
    `repo` as the list's filter narrows it. Within the cooldown a repository is not read again;
    `held_back_since` then says when it last was (as the page's "Refreshed ... ago")."""
    registry = get_registry()
    gateway = get_gateway()
    # As the person may see them (accounts.repo_access): a project or repository they may not
    # see is neither read nor named
    listings = listings_for(request, registry, gateway)
    only = None
    if body["project"]:
        try:
            if body["project"] in listings.hidden_projects:
                raise KeyError(body["project"])
            projects = [registry.project(body["project"])]
        except KeyError:
            raise serializers.ValidationError({"project": "No such project."}) from None
        rule = repo_rules(request.user).get(body["project"])
        projects, only = pull_listing.adjusted(projects, listings, None, rule)
    elif body["scope"] == "yours":
        projects = [
            p
            for p in pull_listing.your_projects(
                registry,
                decisions,
                request.user.get_username(),
                choices=yours_choices(request.user),
            )
            if p.key not in listings.hidden_projects
        ]
        projects, only = pull_listing.adjusted_each(
            projects, listings, yours_repo_rules(request.user)
        )
    else:
        projects = list(registry.projects)
    filters = pull_listing.Filters(repo=body["repo"].strip())
    repos = pull_listing.shown_repos(projects, listings, filters, only)
    try:
        held = pull_sync.press_refresh(repos, gateway=gateway)
    except GitHubUnavailable:
        return unreachable()
    return 200, {
        "repos": sorted(repos, key=str.lower),
        "held_back_since": held.isoformat() if held else None,
    }


# ---------------------------------------------------------------- assignees


def do_assign(request: HttpRequest, pr: PullRequest, body: dict) -> Answer:
    """The Assignees form's Save: 200 with the pull request as it is assigned now. "@me" is the
    person themself."""
    me = request.user.get_username()
    people = {
        key: [me if name == pull_listing.ASSIGNED_TO_ME else name for name in body[key]]
        for key in ("add", "remove")
    }
    outcome = change(request, pr, **people)
    if not outcome.problem:
        return 200, shapes.PullSerializer(pr).data
    if outcome.status == 502:
        return refusal(outcome.problem, "not_assigned", 502, assignees=pr.assignees)
    code = "not_available" if outcome.status == 409 else CODES[outcome.status]
    code = SIGN_IN_AGAIN if outcome.sign_in else code
    return refusal(outcome.problem, code, outcome.status)


# ---------------------------------------------------------------- the API's endpoints


def _respond(answer: Answer) -> Response:
    status, data = answer
    return Response(data, status=status)


def _django(request: Request) -> HttpRequest:
    """The request the pages' code reads (its session and its user)."""
    return request._request


def preview(request: Request) -> Response:
    return _respond(do_preview(_django(request), checked(TestBody, request.data)))


def start(request: Request) -> Response:
    body = checked(StartBody, request.data)
    if not body["confirm"]:
        return _respond(refusal(CONFIRM_REQUIRED, "confirm_required", 400))
    return _respond(do_start(_django(request), body))


def cancel(request: Request, run: TestRun) -> Response:
    return _respond(do_cancel(_django(request), run))


def autofill(request: Request) -> Response:
    return _respond(do_autofill(_django(request), checked(AutofillBody, request.data)))


def refresh(request: Request, decisions: dict) -> Response:
    return _respond(do_refresh(_django(request), checked(RefreshBody, request.data), decisions))


def assign(request: Request, pr: PullRequest) -> Response:
    return _respond(do_assign(_django(request), pr, checked(AssignBody, request.data)))
