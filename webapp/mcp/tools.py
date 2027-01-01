"""The MCP tools: one for each thing the API does, through the same code (api.queries for the
reads, api.writes for the writes), so a tool can do nothing the API, and so the page, would refuse
that person. Each answers (status, data) as the API would; the endpoint turns a status of 400 or
more into a tool error with the same `detail` and `code`.

Starting a test keeps the confirm step, because a client may call tools without asking anyone:
`preview_test_run` is the confirm page (it starts nothing) and gives a `confirm_token`, and
`start_test_run` needs that token, for exactly the same arguments, within CONFIRM_SECONDS. The
token is signed (it holds no secret, and nothing is kept for it) and bound to the person and to
the connection; the start still checks everything again, as the page's start does.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.core import signing
from django.core.paginator import EmptyPage, Paginator
from django.http import Http404, HttpRequest
from rest_framework.exceptions import ValidationError

from api import queries, writes
from api import serializers as shapes
from github import GitHubUnavailable

CONFIRM_SECONDS = 900
CONFIRM_SALT = "mcp.confirm"
NO_CONFIRM = (
    "Starting a test needs the confirm_token that preview_test_run gave for these same "
    "arguments, within 15 minutes. Call preview_test_run first, show the person what would run, "
    "and start it only if they agree."
)
INVALID = "The arguments are not what this tool takes."
MAX_PAGE = 200

Answer = tuple[int, Any]


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    properties: dict
    handler: Callable[[HttpRequest, dict], Answer]
    required: tuple[str, ...] = ()
    writes: bool = False
    hints: dict = field(default_factory=dict)

    def definition(self) -> dict:
        read_only = not self.writes or self.hints.get("readOnlyHint", False)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
            "annotations": {
                "title": self.title,
                "readOnlyHint": read_only,
                "openWorldHint": False,
                **({} if read_only else {"destructiveHint": False, "idempotentHint": False}),
                **self.hints,
            },
        }


def run(tool: Tool, request: HttpRequest, args: dict) -> Answer:
    """The tool's answer, with the API's refusals for bad arguments, a missing object and GitHub
    being unreachable."""
    try:
        return tool.handler(request, args)
    except ValidationError as error:
        return 400, {"detail": INVALID, "code": "invalid", "errors": error.detail}
    except Http404 as missing:
        return 404, {"detail": str(missing) or "Not found.", "code": "not_found"}
    except GitHubUnavailable:
        return writes.unreachable()


# ---------------------------------------------------------------- reads


def _paged(found, shape, args: dict, prepare: Callable[[list], None] | None = None) -> Answer:
    page = queries.number(args, "page") or 1
    size = min(queries.number(args, "page_size") or settings.PULLS_PAGE_SIZE, MAX_PAGE)
    paginator = Paginator(found, max(size, 1))
    try:
        rows = list(paginator.page(page).object_list)
    except EmptyPage:
        return 404, {"detail": "There is no such page.", "code": "not_found"}
    if prepare is not None:
        prepare(rows)
    return 200, {
        "count": paginator.count,
        "page": page,
        "pages": paginator.num_pages,
        "results": shape(rows, many=True).data,
    }


def _strings(args: dict, names) -> dict:
    """Tool arguments as the API's query strings."""
    found = {}
    for name in names:
        value = args.get(name)
        if value is None:
            continue
        found[name] = ("true" if value else "false") if isinstance(value, bool) else str(value)
    return found


PULL_FILTERS = (
    "project",
    "scope",
    "repo",
    "number",
    "state",
    "author",
    "assignee",
    "draft",
    "all_branches",
)
RUN_FILTERS = ("who", "project", "state", "pull", "repo", "number")
AUTOFILL_FILTERS = ("pull", "status")
PAGING = {
    "page": {"type": "integer", "minimum": 1, "description": "Which page, from 1."},
    "page_size": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE},
}
ID = {"id": {"type": "integer", "minimum": 1}}


def _id(args: dict) -> int:
    found = queries.number({"id": args.get("id")}, "id")
    if found is None:
        raise ValidationError({"id": "This argument is required."})
    return found


def list_pull_requests(request, args) -> Answer:
    found = queries.pulls(_strings(args, PULL_FILTERS), request)
    return _paged(found, shapes.PullSerializer, args)


def get_pull_request(request, args) -> Answer:
    return 200, shapes.PullDetailSerializer(queries.pull(_id(args))).data


def list_runs(request, args) -> Answer:
    found = queries.runs(_strings(args, RUN_FILTERS), request.user)
    return _paged(
        found, shapes.RunSerializer, args, lambda rows: queries.follow_runs(rows, request)
    )


def get_run(request, args) -> Answer:
    return 200, shapes.RunDetailSerializer(queries.follow_run(queries.run(_id(args)))).data


def list_autofills(request, args) -> Answer:
    found = queries.autofills(_strings(args, AUTOFILL_FILTERS), request.user)
    return _paged(found, shapes.AutofillSerializer, args)


def get_autofill(request, args) -> Answer:
    return 200, shapes.AutofillSerializer(queries.autofill(_id(args), request.user)).data


def list_projects(request, args) -> Answer:
    return 200, {"projects": queries.projects(request)}


def get_project(request, args) -> Answer:
    return 200, queries.project(str(args.get("key") or ""), request)


def whoami(request, args) -> Answer:
    return 200, queries.me(request)


# ---------------------------------------------------------------- writes


def _test_body(args: dict) -> dict:
    return writes.checked(writes.TestBody, {k: v for k, v in args.items() if k in TEST_KEYS})


def _fingerprint(request: HttpRequest, body: dict) -> dict:
    """What a confirm token is bound to: the person, the connection, and the exact test."""
    token = getattr(request, "api_token", None)
    canonical = json.dumps(
        {key: body.get(key) for key in sorted(TEST_KEYS)}, sort_keys=True, default=str
    )
    return {
        "u": request.user.pk,
        "g": getattr(token, "grant", "") or getattr(token, "pk", ""),
        "h": hashlib.sha256(canonical.encode()).hexdigest(),
    }


def preview_test_run(request, args) -> Answer:
    body = _test_body(args)
    status, data = writes.do_preview(request, body)
    if status == 200 and data.get("starts"):
        data["confirm_token"] = signing.dumps(_fingerprint(request, body), salt=CONFIRM_SALT)
        data["confirm_expires_in"] = CONFIRM_SECONDS
    return status, data


def start_test_run(request, args) -> Answer:
    body = _test_body(args)
    try:
        signed = signing.loads(
            str(args.get("confirm_token", "")), salt=CONFIRM_SALT, max_age=CONFIRM_SECONDS
        )
    except signing.BadSignature:
        return writes.refusal(NO_CONFIRM, "confirm_required", 400)
    if signed != _fingerprint(request, body):
        return writes.refusal(NO_CONFIRM, "confirm_required", 400)
    return writes.do_start(request, body | {"outcome": str(args.get("outcome", ""))})


def cancel_test_run(request, args) -> Answer:
    return writes.do_cancel(request, queries.run(_id(args)))


def start_autofill(request, args) -> Answer:
    body = writes.checked(writes.AutofillBody, {k: args.get(k) for k in AUTOFILL_KEYS})
    return writes.do_autofill(request, body)


def refresh_pull_requests(request, args) -> Answer:
    body = writes.checked(writes.RefreshBody, {k: v for k, v in args.items() if k in REFRESH_KEYS})
    return writes.do_refresh(request, body, queries.decisions(request))


def change_assignees(request, args) -> Answer:
    pr = queries.pull(_id(args))
    body = writes.checked(writes.AssignBody, {k: args[k] for k in ASSIGN_KEYS if k in args})
    return writes.do_assign(request, pr, body)


ASSIGN_KEYS = ("add", "remove")
TEST_KEYS = ("repo", "number", "project", "strategy", "runner", "values")
AUTOFILL_KEYS = ("repo", "number", "project", "strategy")
REFRESH_KEYS = ("project", "scope", "repo")

PEOPLE = {"type": "array", "items": {"type": "string"}, "maxItems": 10}
TARGET = {
    "repo": {"type": "string", "description": "The pull request's repository: owner/name."},
    "number": {"type": "integer", "minimum": 1, "description": "The pull request's number."},
    "project": {"type": "string", "description": "A project's key (list_projects)."},
    "strategy": {"type": "string", "description": "A strategy's key in that project."},
}
TEST = {
    **TARGET,
    "runner": {
        "type": "string",
        "description": "How to run it (a runner's key); left out, the first that starts a run.",
    },
    "values": {
        "type": "object",
        "description": "The form's values by input (get_project lists each strategy's fields). "
        "Left out, a field's default.",
    },
}

TOOLS: tuple[Tool, ...] = (
    Tool(
        "list_pull_requests",
        "List pull requests",
        "Open pull requests of the projects' repositories, newest update first, with their "
        "assignees, checks, reviews and size. scope=yours keeps the projects you are part of "
        "(write access to the root, one of its teams, or asked to review), with those you chose "
        "to add to or leave out of Your projects on the website. project and scope=yours list the "
        "repositories the website lists for you (your choices on a project's tab; scope=yours also "
        "those made for Your projects alone). "
        "A submodule that a "
        "project follows on a branch lists only the pull requests into it, unless all_branches is "
        "true. merged is null for a closed one whose merge has not been read from GitHub yet: not "
        "known.",
        {
            "project": {"type": "string"},
            "scope": {"type": "string", "enum": ["all", "yours"]},
            "repo": {"type": "string", "description": "owner/name"},
            "number": {"type": "integer"},
            "state": {"type": "string", "enum": ["open", "closed", "all"]},
            "author": {"type": "string"},
            "assignee": {
                "type": "string",
                "description": "A GitHub login, @me (you) or @none (assigned to nobody).",
            },
            "draft": {"type": "boolean"},
            "all_branches": {"type": "boolean"},
            **PAGING,
        },
        list_pull_requests,
    ),
    Tool(
        "get_pull_request",
        "Get a pull request",
        "One pull request, with its description, by its id from list_pull_requests.",
        ID,
        get_pull_request,
        required=("id",),
    ),
    Tool(
        "list_runs",
        "List test runs",
        "Every agentic test run, newest first, as the Runs page lists them.",
        {
            "who": {"type": "string", "enum": ["", "mine"]},
            "project": {"type": "string", "description": "A project key, or key/strategy."},
            "state": {
                "type": "string",
                "enum": ["any", "active", "finished", "failed", "cancelled"],
            },
            "pull": {"type": "integer", "description": "A pull request's id."},
            "repo": {"type": "string"},
            "number": {"type": "integer"},
            **PAGING,
        },
        list_runs,
    ),
    Tool(
        "get_run",
        "Get a test run",
        "One run: what was asked, its steps, verdict, what the verdict "
        "leaves open (gap), summary and report link. An active run is "
        "checked with its driver first if its saved state is stale; its state is as of "
        "checked_at.",
        ID,
        get_run,
        required=("id",),
    ),
    Tool(
        "list_autofills",
        "List your autofills",
        "Your own autofills, newest first.",
        {
            "pull": {"type": "integer"},
            "status": {"type": "string", "enum": ["queued", "running", "succeeded", "failed"]},
            **PAGING,
        },
        list_autofills,
    ),
    Tool(
        "get_autofill",
        "Get an autofill",
        "One of your autofills: its status, and once done the values it filled in with a reason "
        "for each, to use as values for preview_test_run.",
        ID,
        get_autofill,
        required=("id",),
    ),
    Tool(
        "list_projects",
        "List projects",
        "The projects: repositories, access rules, strategies with their runners and form "
        "fields, and whether you may start each project's tests.",
        {},
        list_projects,
    ),
    Tool(
        "get_project",
        "Get a project",
        "One project, by its key.",
        {"key": {"type": "string"}},
        get_project,
        required=("key",),
    ),
    Tool(
        "whoami",
        "Who am I",
        "Your GitHub login here, and for each project whether you may start its tests and why.",
        {},
        whoami,
    ),
    Tool(
        "preview_test_run",
        "Preview a test run",
        "The confirm step before starting an agentic test of a pull request: checks everything "
        "the start will check and says exactly what would run, including a warning when the "
        "pull request comes from a fork or a first-time contributor. Starts nothing. Show it to "
        "the person; if they agree, pass its confirm_token to start_test_run with the same "
        "arguments.",
        TEST,
        preview_test_run,
        required=("repo", "number", "project", "strategy"),
        writes=True,
        hints={"readOnlyHint": True},
    ),
    Tool(
        "start_test_run",
        "Start a test run",
        "Starts the agentic test preview_test_run described, on the machines it named: it "
        "builds and runs the pull request's code there. Needs that preview's confirm_token and "
        "the same arguments. Checks everything again, with your access read from GitHub now.",
        {
            **TEST,
            "confirm_token": {"type": "string", "description": "From preview_test_run."},
            "outcome": {"type": "string", "description": "Offline local mode only."},
        },
        start_test_run,
        required=("repo", "number", "project", "strategy", "confirm_token"),
        writes=True,
        hints={"openWorldHint": True},
    ),
    Tool(
        "cancel_test_run",
        "Stop a test run",
        "Stops one of your own active runs, where its strategy can stop. What it had done is "
        "discarded.",
        ID,
        cancel_test_run,
        required=("id",),
        writes=True,
        hints={"destructiveHint": True, "idempotentHint": True, "openWorldHint": True},
    ),
    Tool(
        "start_autofill",
        "Autofill a test's form",
        "Has an agent read the pull request and its code and fill in a strategy's form (it "
        "starts no test). Gives the one already under way for the same test and commit, if any. "
        "Then read it with get_autofill until it is no longer pending.",
        TARGET,
        start_autofill,
        required=("repo", "number", "project", "strategy"),
        writes=True,
        hints={"openWorldHint": True},
    ),
    Tool(
        "refresh_pull_requests",
        "Refresh pull requests",
        "Reads a list's pull requests from GitHub now, as a list's Refresh button does: a "
        "project's, yours, or all, optionally one repository. Within the cooldown it reads "
        "nothing again and says when it last did. A project's and yours are as your tabs list them "
        "(with your choices of repositories).",
        {
            "project": {"type": "string"},
            "scope": {"type": "string", "enum": ["all", "yours"]},
            "repo": {"type": "string"},
        },
        refresh_pull_requests,
        writes=True,
        hints={"idempotentHint": True, "openWorldHint": True},
    ),
    Tool(
        "change_assignees",
        "Change a pull request's assignees",
        "Assigns a pull request on GitHub to more people, takes people off it, or both; anyone "
        "else assigned stays. Takes effect at once, and GitHub notifies the people added, so do "
        "it only when the person asked for these people on this pull request. Needs triage "
        "access or more to its repository, asked of GitHub now. Answers with the pull request "
        "as it is assigned now.",
        {
            "id": {
                "type": "integer",
                "minimum": 1,
                "description": "The pull request's id, from list_pull_requests.",
            },
            "add": {**PEOPLE, "description": "GitHub logins to assign; @me for yourself."},
            "remove": {**PEOPLE, "description": "GitHub logins to take off; @me for yourself."},
        },
        change_assignees,
        required=("id",),
        writes=True,
        hints={"destructiveHint": True, "idempotentHint": True, "openWorldHint": True},
    ),
)

BY_NAME = {tool.name: tool for tool in TOOLS}
