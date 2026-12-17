"""What housekeeping learned from GitHub, in the admin: shown, never changed."""

from django.contrib import admin

from osaid_review.admin_tools import ReadOnlyAdmin, when

from .models import AccessDecision, Fact, Installation, RepoReader, Run


@admin.register(Run)
class RunAdmin(ReadOnlyAdmin):
    needs_every_repo = True
    list_display = (
        when("started_at", "Started"),
        when("finished_at", "Finished"),
        "ok",
        "step_count",
    )
    list_filter = ("ok", "started_at")
    date_hierarchy = "started_at"

    @admin.display(description="Steps")
    def step_count(self, obj) -> int:
        return len(obj.steps or [])


@admin.register(Installation)
class InstallationAdmin(ReadOnlyAdmin):
    needs_every_repo = True
    list_display = (
        "connection",
        "account",
        "account_type",
        "selection",
        "covers",
        when("seen_at", "Seen"),
    )
    list_filter = ("connection", "account_type", "selection")
    search_fields = ("account",)
    ordering = ("connection", "account")

    @admin.display(description="Repositories")
    def covers(self, obj) -> str:
        return "all" if obj.selection == "all" else str(len(obj.repositories or []))


@admin.register(Fact)
class FactAdmin(ReadOnlyAdmin):
    needs_every_repo = True
    list_display = ("name", "value", when("checked_at", "Checked"))
    search_fields = ("name",)
    ordering = ("name",)


@admin.register(RepoReader)
class RepoReaderAdmin(ReadOnlyAdmin):
    needs_every_repo = True
    list_display = ("login", "repo", "allowed", when("checked_at", "Checked"))
    list_filter = ("allowed",)
    search_fields = ("login", "repo")
    ordering = ("login", "repo")


@admin.register(AccessDecision)
class AccessDecisionAdmin(ReadOnlyAdmin):
    needs_every_repo = True  # a reason can name a private repository
    list_display = ("login", "kind", "__str__", when("checked_at", "Checked"))
    list_filter = ("kind",)
    search_fields = ("login",)
    ordering = ("login", "kind")
