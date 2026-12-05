"""The API's endpoints. The reads read the database (and the registry) and leave GitHub alone:
the gate in front of them has already checked the person's access, as it does for every page.
The writes are the pages' buttons, through the same code as the pages (api.writes)."""

from django.db.models import Q
from django.db.models.functions import Lower
from django.http import Http404
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.access import project_decisions
from autofill import runner as autofill_runner
from autofill.models import STATUSES, Autofill
from github import GitHubUnavailable
from pulls import discovery
from pulls import listing as pull_listing
from pulls.models import PullRequest
from registry import get_registry
from runs import listing
from runs.models import TestRun

from . import serializers, writes

TRUE = ("1", "true", "yes")
FALSE = ("0", "false", "no")


class Unavailable(APIException):
    status_code = 503
    default_detail = "Could not verify your access with GitHub. Try again later."
    default_code = "github_unavailable"


def _decisions(request: Request) -> dict:
    try:
        return project_decisions(request)
    except GitHubUnavailable:
        raise Unavailable() from None


def _flag(request: Request, name: str) -> bool | None:
    value = request.query_params.get(name, "").lower()
    if value in TRUE:
        return True
    if value in FALSE:
        return False
    if value:
        raise ValidationError({name: "Use true or false."})
    return None


def _number(request: Request, name: str) -> int | None:
    value = request.query_params.get(name, "")
    if not value:
        return None
    if not value.isdigit():
        raise ValidationError({name: "A whole number."})
    return int(value)


def _project_repos(projects) -> set[str]:
    """The lower-case names of every repository the projects list, as discovery saved them."""
    return {entry.repo.lower() for p in projects for entry in discovery.project_repos(p)}


class ReadOnly(viewsets.GenericViewSet):
    http_method_names = ["get", "head", "options"]


class Actions(viewsets.GenericViewSet):
    """Reads, and the POSTs of the pages' buttons: never PUT, PATCH or DELETE."""

    http_method_names = ["get", "head", "options", "post"]


# ---------------------------------------------------------------- pull requests


class PullViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Pull requests as saved: those of every repository a project lists, and those opened by
    link in a fork of one. Newest update first.

    Filters: `project` (a key), `scope=yours` (the projects with a test you may start, as on the
    home page), `repo` (owner/name), `number`, `state` (open, the default; closed; all), `author`,
    `draft` (true or false)."""

    def get_serializer_class(self):
        return (
            serializers.PullDetailSerializer
            if self.action == "retrieve"
            else (serializers.PullSerializer)
        )

    def _visible(self):
        listed = _project_repos(get_registry().projects)
        return (
            PullRequest.objects.select_related("repository")
            .annotate(repo_lower=Lower("repository__full_name"))
            .filter(repository__readable=True)
            .filter(Q(repo_lower__in=listed) | ~Q(repository__memberships=[]))
        )

    def get_queryset(self):
        pulls = self._visible()
        if self.action != "list":
            return pulls
        params = self.request.query_params
        registry = get_registry()
        key = params.get("project", "")
        if key:
            try:
                project = registry.project(key)
            except KeyError:
                raise ValidationError({"project": "No such project."}) from None
            pulls = pulls.filter(repo_lower__in=_project_repos([project]))
        scope = params.get("scope", "all")
        if scope == "yours":
            yours = pull_listing.your_projects(registry, _decisions(self.request))
            pulls = pulls.filter(repo_lower__in=_project_repos(yours))
        elif scope != "all":
            raise ValidationError({"scope": "all or yours."})
        if params.get("repo"):
            pulls = pulls.filter(repo_lower=params["repo"].lower())
        number = _number(self.request, "number")
        if number is not None:
            pulls = pulls.filter(number=number)
        state = params.get("state", "open")
        if state in ("open", "closed"):
            pulls = pulls.filter(state=state)
        elif state != "all":
            raise ValidationError({"state": "open, closed or all."})
        if params.get("author"):
            pulls = pulls.filter(author_login__iexact=params["author"])
        draft = _flag(self.request, "draft")
        if draft is not None:
            pulls = pulls.filter(draft=draft)
        return pulls.order_by("-updated_at", "-id")

    @action(detail=False, methods=["post"])
    def refresh(self, request: Request) -> Response:
        """A list's Refresh button (api.writes.refresh)."""
        return writes.refresh(request, _decisions(request))


# ---------------------------------------------------------------- runs


class RunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Every run, newest first, as the runs page lists them: anyone signed in sees them all.

    Filters, as on the runs page: `who=mine`, `project` (a key, or key/strategy), `state` (any,
    active, finished, failed, cancelled); and `pull` (an id from /pulls/), `repo`, `number`.

    A run's state is what was saved when it was last checked (`checked_at`); its page, and the
    page's runs/<id>/status.json, ask the driver for news.

    POST /runs/preview/ is the confirm step, POST /runs/ the confirm page's Start button, and
    POST /runs/<id>/cancel/ the run page's Stop (api.writes)."""

    def create(self, request: Request) -> Response:
        return writes.start(request)

    @action(detail=False, methods=["post"])
    def preview(self, request: Request) -> Response:
        return writes.preview(request)

    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk=None) -> Response:
        return writes.cancel(request, self.get_object())

    def get_serializer_class(self):
        return (
            serializers.RunDetailSerializer
            if self.action == "retrieve"
            else (serializers.RunSerializer)
        )

    def get_queryset(self):
        runs = TestRun.objects.select_related("pull__repository")
        if self.action != "list":
            return runs
        params = self.request.query_params
        state = params.get("state", "any")
        if state not in dict(listing.STATE_CHOICES):
            raise ValidationError({"state": "any, active, finished, failed or cancelled."})
        runs = listing.apply(runs, listing.Filters.from_query(params), self.request.user)
        pull = _number(self.request, "pull")
        if pull is not None:
            runs = runs.filter(pull_id=pull)
        if params.get("repo"):
            runs = runs.filter(repo__iexact=params["repo"])
        number = _number(self.request, "number")
        if number is not None:
            runs = runs.filter(number=number)
        return runs


# ---------------------------------------------------------------- autofills


class AutofillViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Your own autofills, newest first (nobody else's: as on their pages, another person's is not
    found). Filters: `pull` (an id), `status` (queued, running, succeeded, failed).

    POST /autofills/ is the Autofill button (api.writes.autofill)."""

    serializer_class = serializers.AutofillSerializer

    def create(self, request: Request) -> Response:
        return writes.autofill(request)

    def get_queryset(self):
        mine = Autofill.objects.select_related("pull__repository").filter(
            requested_by_id=self.request.user.pk
        )
        if self.action != "list":
            return mine
        pull = _number(self.request, "pull")
        if pull is not None:
            mine = mine.filter(pull_id=pull)
        status = self.request.query_params.get("status", "")
        if status:
            if status not in STATUSES:
                raise ValidationError({"status": ", ".join(STATUSES)})
            mine = mine.filter(status=status)
        return mine

    def get_object(self):
        autofill = super().get_object()
        autofill_runner.expire_if_stale(autofill)  # as its page does: one whose process died
        return autofill


# ---------------------------------------------------------------- projects and you


class ProjectViewSet(ReadOnly):
    """The projects, their repositories and strategies, as the Test strategies page shows them,
    with whether you may start each project's tests."""

    lookup_field = "key"
    lookup_value_regex = r"[\w-]+"
    pagination_class = None

    def list(self, request: Request) -> Response:
        decisions = _decisions(request)
        return Response(
            [
                serializers.project_data(p, discovery.project_repos(p), decisions.get(p.key))
                for p in get_registry().projects
            ]
        )

    def retrieve(self, request: Request, key: str) -> Response:
        try:
            project = get_registry().project(key)
        except KeyError:
            raise Http404("No such project.") from None
        decision = _decisions(request).get(project.key)
        return Response(
            serializers.project_data(project, discovery.project_repos(project), decision)
        )


class MeViewSet(ReadOnly):
    """Who you are signed in as, and the projects whose tests you may start. It also sets the
    csrftoken cookie, which a session's writes send back as X-CSRFToken."""

    pagination_class = None

    @method_decorator(ensure_csrf_cookie)
    def list(self, request: Request) -> Response:
        decisions = _decisions(request)
        return Response(
            {
                "login": request.user.get_username(),
                "projects": {
                    key: serializers.decision_data(decision) for key, decision in decisions.items()
                },
            }
        )
