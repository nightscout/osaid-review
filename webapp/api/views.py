"""The API's endpoints. The reads read the database (and the registry) through api.queries, which
the MCP server's tools use too, and leave GitHub alone: the gate in front of them has already
checked the person's access, as it does for every page. The one exception is a run that is
shown, which is brought up to date as its page brings it (api.queries.follow_run). The writes are
the pages' buttons, through the same code as the pages (api.writes)."""

from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from autofill import runner as autofill_runner
from github import GitHubUnavailable

from . import queries, serializers, writes


class Unavailable(APIException):
    status_code = 503
    default_detail = "Could not verify your access with GitHub. Try again later."
    default_code = "github_unavailable"


def _decisions(request: Request) -> dict:
    try:
        return queries.decisions(request)
    except GitHubUnavailable:
        raise Unavailable() from None


def _or_unavailable(read, *args):
    try:
        return read(*args)
    except GitHubUnavailable:
        raise Unavailable() from None


class ReadOnly(viewsets.GenericViewSet):
    http_method_names = ["get", "head", "options"]


class Actions(viewsets.GenericViewSet):
    """Reads, and the POSTs of the pages' buttons: never PUT, PATCH or DELETE."""

    http_method_names = ["get", "head", "options", "post"]


# ---------------------------------------------------------------- pull requests


class PullViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Pull requests as saved (api.queries.pulls for the filters), newest update first. POST
    /pulls/refresh/ is a list's Refresh button, and POST /pulls/<id>/assignees/ its page's
    Assignees form (api.writes)."""

    def get_serializer_class(self):
        if self.action == "retrieve":
            return serializers.PullDetailSerializer
        return serializers.PullSerializer

    def get_queryset(self):
        if self.action != "list":
            return queries.visible_pulls()
        return _or_unavailable(queries.pulls, self.request.query_params, self.request)

    @action(detail=False, methods=["post"])
    def refresh(self, request: Request) -> Response:
        return writes.refresh(request, _decisions(request))

    @action(detail=True, methods=["post"])
    def assignees(self, request: Request, pk=None) -> Response:
        return writes.assign(request, self.get_object())


# ---------------------------------------------------------------- runs


class RunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Every run, newest first, as the runs page lists them: anyone signed in sees them all
    (api.queries.runs for the filters).

    A run's state is what was saved when it was last checked (`checked_at`). A thread in each
    web worker checks the active runs every 30 seconds (runs.background); a read also asks the
    driver about a run it shows whose saved state is stale, as the run page and the Runs page do
    (api.queries.follow_run, follow_runs).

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
        if self.action == "retrieve":
            return serializers.RunDetailSerializer
        return serializers.RunSerializer

    def get_queryset(self):
        if self.action != "list":
            return queries.all_runs()
        return queries.runs(self.request.query_params, self.request.user)

    def get_object(self):
        run = super().get_object()
        if self.action == "retrieve":
            queries.follow_run(run)
        return run

    def paginate_queryset(self, queryset):
        page = super().paginate_queryset(queryset)
        if page is not None and self.action == "list":
            queries.follow_runs(page, self.request)
        return page


# ---------------------------------------------------------------- autofills


class AutofillViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, Actions):
    """Your own autofills, newest first (api.queries.autofills). POST /autofills/ is the
    Autofill button (api.writes)."""

    serializer_class = serializers.AutofillSerializer

    def create(self, request: Request) -> Response:
        return writes.autofill(request)

    def get_queryset(self):
        if self.action != "list":
            return queries.own_autofills(self.request.user)
        return queries.autofills(self.request.query_params, self.request.user)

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
        return Response(_or_unavailable(queries.projects, request))

    def retrieve(self, request: Request, key: str) -> Response:
        return Response(_or_unavailable(queries.project, key, request))


class MeViewSet(ReadOnly):
    """Who you are signed in as, and the projects whose tests you may start. It also sets the
    csrftoken cookie, which a session's writes send back as X-CSRFToken."""

    pagination_class = None

    @method_decorator(ensure_csrf_cookie)
    def list(self, request: Request) -> Response:
        return Response(_or_unavailable(queries.me, request))
