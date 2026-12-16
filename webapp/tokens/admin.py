"""API tokens, MCP clients and authorization codes in the admin: shown, never changed, and never
with a digest. A token is revoked by its owner on the API tokens page."""

from django.contrib import admin
from django.utils import timezone

from osaid_review.admin_tools import ReadOnlyAdmin, when

from .models import ApiToken, AuthorizationCode, OAuthClient


class TokenStatusFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return [("active", "Active"), ("revoked", "Revoked"), ("expired", "Expired")]

    def queryset(self, request, queryset):
        now = timezone.now()
        if self.value() == "active":
            return queryset.filter(revoked_at__isnull=True, expires_at__gt=now)
        if self.value() == "revoked":
            return queryset.filter(revoked_at__isnull=False)
        if self.value() == "expired":
            return queryset.filter(revoked_at__isnull=True, expires_at__lte=now)
        return queryset


@admin.register(ApiToken)
class ApiTokenAdmin(ReadOnlyAdmin):
    every_repo_fields = ("access", "repo_access")
    hidden = ("digest",)
    list_display = (
        "name",
        "user",
        "kind",
        "scope",
        "prefix",
        "status",
        when("created_at", "Made"),
        when("expires_at", "Expires"),
        when("last_used_at", "Last used"),
    )
    list_filter = (TokenStatusFilter, "kind", "scope", "created_at")
    search_fields = ("name", "prefix", "user__username", "client__name")
    date_hierarchy = "created_at"
    list_select_related = ("user", "client")

    @admin.display(description="Status")
    def status(self, obj) -> str:
        return obj.status


@admin.register(OAuthClient)
class OAuthClientAdmin(ReadOnlyAdmin):
    list_display = (
        "name",
        "client_id",
        "metadata_document",
        when("created_at", "First seen"),
        when("last_used_at", "Last used"),
    )
    list_filter = ("metadata_document",)
    search_fields = ("name", "client_id")


@admin.register(AuthorizationCode)
class AuthorizationCodeAdmin(ReadOnlyAdmin):
    hidden = ("digest", "code_challenge")
    list_display = (
        "id",
        "client",
        "user",
        "scope",
        when("created_at", "Made"),
        when("expires_at", "Expires"),
        when("used_at", "Used"),
    )
    list_filter = ("scope", "created_at")
    search_fields = ("user__username", "client__name")
    list_select_related = ("user", "client")
