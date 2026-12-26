"""Agentic reviews in the admin: shown, never changed."""

from django.contrib import admin

from osaid_review.admin_tools import EMPTY, ReadOnlyAdmin, app_link, when
from runs.admin import ProjectFilter

from .models import AgenticReview


@admin.register(AgenticReview)
class AgenticReviewAdmin(ReadOnlyAdmin):
    repo_scope = {"repository": "pull__repository", "project": "project_key", "name": "repo"}
    list_display = (
        "id",
        "pull_request",
        "commit",
        "project_key",
        "trigger",
        "status",
        "tier",
        "found",
        "requested_login",
        when("created_at", "Asked for"),
    )
    list_display_links = ("id", "pull_request")
    list_filter = (ProjectFilter, "status", "trigger", "tier", "backend", "created_at")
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
                    "head_sha",
                    "project_key",
                    "trigger",
                    "requested_by",
                    "requested_login",
                    "created_at",
                    "started_at",
                    "finished_at",
                )
            },
        ),
        (
            "How it ran",
            {"fields": ("status", "attempts", "tier", "backend", "model", "pid", "host", "error")},
        ),
        (
            "Comment on the pull request",
            {"fields": ("post_comment", "page_url", "comment_url", "comment_error")},
        ),
        ("What it cost", {"fields": ("usage_json",)}),
        ("Record and trace", {"classes": ("collapse",), "fields": ("record_json", "trace_json")}),
    )

    @admin.display(description="Pull request", ordering="repo")
    def pull_request(self, obj) -> str:
        return f"{obj.repo}#{obj.number}"

    @admin.display(description="Commit", ordering="head_sha")
    def commit(self, obj) -> str:
        return obj.short_sha

    @admin.display(description="Found")
    def found(self, obj) -> str:
        return obj.headline if obj.record else EMPTY

    @admin.display(description="Its page")
    def in_app(self, obj) -> str:
        return app_link(obj.path, "This review in osaid-review")
