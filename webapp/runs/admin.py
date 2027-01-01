"""Test runs and the audit log in the admin: shown, never changed."""

from django.contrib import admin

from osaid_review.admin_tools import (
    EMPTY,
    ReadOnlyAdmin,
    app_link,
    object_link,
    user_link,
    when,
)

from .models import AuditEvent, TestRun


class ProjectFilter(admin.SimpleListFilter):
    """A `project_key` column as a filter by the project's name."""

    title = "project"
    parameter_name = "project_key"

    def lookups(self, request, model_admin):
        from registry import get_registry

        names = {p.key: p.name for p in get_registry().projects}
        # From the rows the person may see (ReadOnlyAdmin.repo_scope): no hidden project's key
        keys = model_admin.get_queryset(request).order_by().values_list("project_key", flat=True)
        return [(key, names.get(key, key)) for key in sorted(set(keys)) if key]

    def queryset(self, request, queryset):
        return queryset.filter(project_key=self.value()) if self.value() else queryset


@admin.register(TestRun)
class TestRunAdmin(ReadOnlyAdmin):
    repo_scope = {
        "repository": "pull__repository",
        "project": "project_key",
        "name": "repo",
        "strategy": "strategy_key",
    }
    list_display = (
        "id",
        "pull_request",
        "what",
        "result",
        "requested_by",
        when("created_at", "Asked for"),
    )
    list_display_links = ("id", "pull_request")
    list_filter = (ProjectFilter, "state", "verdict", "runner_key", "local_mode", "created_at")
    search_fields = ("repo", "title", "requested_login", "external_id", "head_sha_at_request")
    date_hierarchy = "created_at"
    list_select_related = ("requested_by", "pull__repository")
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "in_app",
                    "pull",
                    "title",
                    "requested_by",
                    "requested_login",
                    "created_at",
                    "via_token",
                )
            },
        ),
        (
            "What was run",
            {
                "fields": (
                    "project_key",
                    "strategy_key",
                    "runner_key",
                    "role",
                    "head_sha_at_request",
                    "head_repo",
                    "is_fork",
                    "author_login",
                    "author_association",
                    "instructions",
                    "inputs_json",
                    "options_json",
                    "field_values_json",
                )
            },
        ),
        (
            "How it went",
            {
                "fields": (
                    "state",
                    "conclusion",
                    "failure_reason",
                    "started_at",
                    "completed_at",
                    "synced_at",
                    "cancelled_by_login",
                    "cancelled_at",
                    "external_id",
                    "external_url",
                    "driver_used",
                    "local_mode",
                    "steps_json",
                )
            },
        ),
        (
            "Result",
            {
                "fields": (
                    "verdict",
                    "gap",
                    "summary",
                    "comment",
                    "tested_json",
                    "results_state",
                    "report_key",
                )
            },
        ),
        (
            "Snapshot and driver state",
            {"classes": ("collapse",), "fields": ("strategy_snapshot_json", "driver_state_json")},
        ),
    )

    @admin.display(description="Pull request", ordering="repo")
    def pull_request(self, obj) -> str:
        return f"{obj.repo}#{obj.number}"

    @admin.display(description="Test", ordering="project_key")
    def what(self, obj) -> str:
        return f"{obj.project_name}: {obj.label}"

    @admin.display(description="Result", ordering="state")
    def result(self, obj) -> str:
        """As the app's own list of runs says it: the verdict once there is one, else the state."""
        return obj.result_display[0]

    @admin.display(description="Its page")
    def in_app(self, obj) -> str:
        return app_link(obj.path, f"Run {obj.pk} in osaid-review")


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyAdmin):
    repo_scope = {
        "repository": "pull__repository",
        "project": "project_key",
        "name": "repo",
        "strategy": "strategy_key",
    }
    list_display = (when("at", "At"), "action", "who", "project_key", "about", "short_detail")
    list_filter = ("action", ProjectFilter, "at")
    search_fields = ("login", "repo", "detail")
    date_hierarchy = "at"
    list_select_related = ("run", "pull__repository")
    fields = (
        "at",
        "action",
        "who",
        "project_key",
        "strategy_key",
        "pull",
        "repo",
        "number",
        "run",
        "via_token",
        "detail",
        "inputs_json",
    )

    @admin.display(description="Who", ordering="login")
    def who(self, obj) -> str:
        return user_link(obj.login)

    @admin.display(description="Pull request", ordering="repo")
    def about(self, obj) -> str:
        if not obj.repo:
            return EMPTY
        label = f"{obj.repo}#{obj.number}" if obj.number else obj.repo
        return object_link(obj.pull, label) if obj.pull_id else label

    @admin.display(description="Detail")
    def short_detail(self, obj) -> str:
        return obj.detail if len(obj.detail) <= 90 else f"{obj.detail[:90]}…"
