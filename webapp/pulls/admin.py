"""Pull requests and repositories in the admin: what was saved from GitHub, shown and never
changed (the sync would overwrite it anyway)."""

from django.contrib import admin
from django.db.models import Count
from django.utils.html import format_html

from osaid_review.admin_tools import ReadOnlyAdmin, app_link, list_link, when
from reviews.models import AgenticReview
from runs.models import TestRun

from .models import (
    GitHubEvent,
    KeptRead,
    ProjectRepo,
    PullRequest,
    Repository,
    RepositoryName,
)


@admin.register(PullRequest)
class PullRequestAdmin(ReadOnlyAdmin):
    repo_scope = {"repository": "repository"}
    list_display = (
        "name",
        "title",
        "author_login",
        "state",
        "draft",
        "checks_state",
        "run_count",
        when("updated_at", "Updated"),
    )
    list_display_links = ("name", "title")
    # Only the repositories of the rows the person may see (a plain filter lists every one)
    list_filter = (
        "state",
        "draft",
        "merged",
        "is_fork",
        "checks_state",
        ("repository", admin.RelatedOnlyFieldListFilter),
    )
    search_fields = ("title", "author_login", "repository__full_name", "head_ref", "head_sha")
    date_hierarchy = "updated_at"
    list_select_related = ("repository",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "in_app",
                    "repository",
                    "number",
                    "title",
                    "author_login",
                    "author_association",
                    "state",
                    "draft",
                    "merged",
                    "html_url",
                    "updated_at",
                    "seen_at",
                    "activity",
                )
            },
        ),
        (
            "Branches",
            {"fields": ("head_ref", "head_sha", "head_repo", "is_fork", "base_ref", "labels_json")},
        ),
        (
            "Checks and reviews, as the lists show them",
            {
                "fields": (
                    "checks_state",
                    "checks_passed",
                    "checks_failed",
                    "checks_running",
                    "review_decision",
                    "comment_count",
                    "people_json",
                    "additions",
                    "deletions",
                    "facts_sha",
                    "facts_at",
                )
            },
        ),
        ("Description", {"classes": ("collapse",), "fields": ("body",)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(run_total=Count("runs"))

    @admin.display(description="Pull request", ordering="repository__full_name")
    def name(self, obj) -> str:
        return str(obj)

    @admin.display(description="Runs", ordering="run_total")
    def run_count(self, obj) -> int:
        return obj.run_total

    @admin.display(description="Its page")
    def in_app(self, obj) -> str:
        return app_link(obj.path, f"{obj} in osaid-review")

    @admin.display(description="Here")
    def activity(self, obj):
        runs = TestRun.objects.filter(pull=obj).count()
        reviews = AgenticReview.objects.filter(pull=obj).count()
        return format_html(
            "{} · {}",
            list_link(TestRun, f"{runs} test runs", pull__id__exact=obj.pk),
            list_link(AgenticReview, f"{reviews} agentic reviews", pull__id__exact=obj.pk),
        )


@admin.register(Repository)
class RepositoryAdmin(ReadOnlyAdmin):
    repo_scope = {"repository": "pk"}
    list_display = (
        "full_name",
        "pull_count",
        "private",
        "fork",
        "parent",
        "readable",
        when("fetched_at", "Pull requests read"),
        when("last_error_at", "Last error"),
    )
    list_filter = ("private", "fork", "readable")
    search_fields = ("full_name", "parent", "ancestor")
    ordering = ("full_name",)
    fieldsets = (
        (None, {"fields": ("full_name", "github_id", "pull_requests")}),
        (
            "Fork resolution",
            {
                "fields": (
                    "private",
                    "fork",
                    "parent",
                    "ancestor",
                    "readable",
                    "resolved_at",
                    "memberships_json",
                    "chain_json",
                )
            },
        ),
        (
            "Sync of its open pull requests",
            {"fields": ("fetched_at", "refreshed_at", "last_error_at", "etag")},
        ),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(pull_total=Count("pulls"))

    @admin.display(description="Pull requests", ordering="pull_total")
    def pull_count(self, obj) -> int:
        return obj.pull_total

    @admin.display(description="Pull requests")
    def pull_requests(self, obj):
        return list_link(PullRequest, f"{obj.pull_total} saved", repository__id__exact=obj.pk)


@admin.register(ProjectRepo)
class ProjectRepoAdmin(ReadOnlyAdmin):
    repo_scope = {"repository": "repository", "project": "project"}
    list_display = ("project", "repository", "role", "source", when("discovered_at", "Found"))
    list_filter = ("project", "role", "source")
    search_fields = ("repository__full_name",)
    list_select_related = ("repository",)
    ordering = ("project", "role", "repository__full_name")


@admin.register(RepositoryName)
class RepositoryNameAdmin(ReadOnlyAdmin):
    repo_scope = {"repository": "repository", "name": "name"}
    list_display = ("name", "repository", when("left_at", "Until"))
    search_fields = ("name", "repository__full_name")
    list_select_related = ("repository",)


@admin.register(KeptRead)
class KeptReadAdmin(ReadOnlyAdmin):
    """The reads a pull request's page is drawn from (pulls.prdata), when each was made. The
    answers themselves are pickled and not shown."""

    repo_scope = {"repository": "pull__repository"}
    list_display = ("pull", "name", "args", when("fetched_at", "Read from GitHub"))
    list_filter = ("name",)
    search_fields = ("pull__repository__full_name",)
    list_select_related = ("pull__repository",)
    fields = ("pull", "name", "args", "fetched_at")
    ordering = ("-fetched_at",)


@admin.register(GitHubEvent)
class GitHubEventAdmin(ReadOnlyAdmin):
    """What GitHub's webhook delivered (pulls.webhook), and when it was read for."""

    repo_scope = {"repository": "repository"}
    list_display = (
        "event",
        "action",
        "repository",
        when("received_at", "Received"),
        when("handled_at", "Handled"),
    )
    list_filter = ("event",)
    search_fields = ("repository__full_name", "sha", "delivery")
    list_select_related = ("repository",)
    ordering = ("-received_at",)
