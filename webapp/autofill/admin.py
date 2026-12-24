"""Autofills in the admin: shown, never changed."""

from django.contrib import admin

from osaid_review.admin_tools import ReadOnlyAdmin, app_link, when
from runs.admin import ProjectFilter

from .models import Autofill


@admin.register(Autofill)
class AutofillAdmin(ReadOnlyAdmin):
    repo_scope = {
        "repository": "pull__repository",
        "project": "project_key",
        "name": "repo",
        "strategy": "strategy_key",
    }
    list_display = (
        "id",
        "pull_request",
        "project_key",
        "strategy_key",
        "status",
        "backend",
        "model",
        "spent",
        "requested_by",
        when("created_at", "Asked for"),
    )
    list_display_links = ("id", "pull_request")
    list_filter = (ProjectFilter, "status", "backend", "model", "created_at")
    search_fields = ("repo", "requested_login", "head_sha")
    date_hierarchy = "created_at"
    list_select_related = ("requested_by",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "in_app",
                    "pull",
                    "requested_by",
                    "requested_login",
                    "created_at",
                    "started_at",
                    "finished_at",
                )
            },
        ),
        (
            "What it filled",
            {"fields": ("project_key", "strategy_key", "head_sha", "role", "form_repo")},
        ),
        (
            "How it ran",
            {"fields": ("status", "attempts", "backend", "model", "pid", "host", "error")},
        ),
        ("What it answered", {"fields": ("values_json", "reasons_json", "usage_json")}),
        ("Trace", {"classes": ("collapse",), "fields": ("trace_json",)}),
    )

    @admin.display(description="Pull request", ordering="repo")
    def pull_request(self, obj) -> str:
        return f"{obj.repo}#{obj.number}"

    @admin.display(description="Spent")
    def spent(self, obj) -> str:
        return obj.spent

    @admin.display(description="Its page")
    def in_app(self, obj) -> str:
        return app_link(obj.path, f"Autofill {obj.pk} in osaid-review")
