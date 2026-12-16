"""What every app's admin.py shares: pages that only show, JSON a person can read, and links
between the records and to the app's own page for them."""

import json

from django.contrib import admin
from django.contrib.admin.utils import flatten_fieldsets
from django.db import models
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html
from django.utils.http import urlencode

EMPTY = "-"  # as Django's admin shows an empty value
# A list cell or a page shows this much of a JSON value; a run's trace can be megabytes
JSON_LIMIT = 60_000


def pretty_json(value) -> str:
    """A JSON value indented, in a block that wraps and scrolls."""
    if value in (None, "", [], {}):
        return EMPTY
    text = json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False, default=str)
    if len(text) > JSON_LIMIT:
        text = f"{text[:JSON_LIMIT]}\n… ({len(text) - JSON_LIMIT:,} more characters)"
    return format_html('<pre class="json">{}</pre>', text)


def when(field: str, label: str):
    """A list column for a date and time, short enough to leave room for the rest (UTC, as the
    server keeps it), sorted by the column itself."""

    @admin.display(description=label, ordering=field)
    def show(obj):
        value = getattr(obj, field)
        return value.strftime("%Y-%m-%d %H:%M") if value else EMPTY

    show.__name__ = "when"  # the cell's class in a list: field-when
    return show


def admin_url(obj) -> str:
    """The admin page of a saved object, "" when its model has none."""
    try:
        return reverse(f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change", args=[obj.pk])
    except NoReverseMatch:
        return ""


def object_link(obj, text: str = "") -> str:
    if obj is None:
        return EMPTY
    url = admin_url(obj)
    label = text or str(obj)
    return format_html('<a href="{}">{}</a>', url, label) if url else label


def list_url(model, **filters) -> str:
    """A model's list in the admin, filtered."""
    url = reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist")
    return f"{url}?{urlencode(filters)}" if filters else url


def list_link(model, text, **filters) -> str:
    return format_html('<a href="{}">{}</a>', list_url(model, **filters), text)


def user_link(login: str) -> str:
    """A GitHub login as a link to that person's admin page, when they have a user here."""
    from django.contrib.auth import get_user_model

    if not login:
        return EMPTY
    user = get_user_model().objects.filter(username=login).first()
    return object_link(user) if user is not None else login


def app_link(path: str, text: str = "Open in osaid-review") -> str:
    """A link out of the admin to the app's own page."""
    return format_html('<a class="app-link" href="{}">{}</a>', path, text) if path else EMPTY


class ReadOnlyAdmin(admin.ModelAdmin):
    """A model the admin shows and never changes: these rows are the app's own records, written
    by its code, and what they say is relied on (a run's inputs, the audit log).

    With no `fields` or `fieldsets`, every column is shown but those in `hidden`. Each JSON
    column `x` also has `x_json`, the value indented; a page that lists its own fields uses that
    name, and the default page uses it for every JSON column.
    """

    actions = None
    hidden: tuple[str, ...] = ()
    show_full_result_count = False
    list_per_page = 50
    # What ties a row to a repository or a project, so that a row of one the person cannot read
    # on GitHub is left out of every list and page (accounts.repo_access; the keyword arguments
    # of RepoAccess.visible). Staff and superusers are not exempt.
    repo_scope: dict[str, str] | None = None
    # Rows that name repositories where no field can filter them (housekeeping's records, the
    # admin's own log): shown only to someone who may see every repository
    needs_every_repo = False
    # Columns shown only to someone who may see every repository (they hold names of private
    # repositories, or reasons that name them)
    every_repo_fields: tuple[str, ...] = ()

    def __init__(self, model, admin_site) -> None:
        for field in model._meta.concrete_fields:
            if isinstance(field, models.JSONField):
                setattr(self, f"{field.name}_json", self._json_display(field))
        super().__init__(model, admin_site)

    @staticmethod
    def _json_display(field):
        @admin.display(description=field.verbose_name.capitalize())
        def show(obj):
            return pretty_json(getattr(obj, field.name))

        return show

    @staticmethod
    def _hides_some(request) -> bool:
        from accounts import repo_access

        return bool(repo_access.for_request(request).hidden_names())

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if self.repo_scope:
            from accounts import repo_access

            queryset = repo_access.for_request(request).visible(queryset, **self.repo_scope)
        return queryset

    def has_view_permission(self, request, obj=None) -> bool:
        if self.needs_every_repo and self._hides_some(request):
            return False
        return super().has_view_permission(request, obj)

    def has_module_permission(self, request) -> bool:
        if self.needs_every_repo and self._hides_some(request):
            return False
        return super().has_module_permission(request)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def get_fields(self, request, obj=None):
        if self.fields:
            return self.fields
        hidden = set(self.hidden)
        if self.every_repo_fields and self._hides_some(request):
            hidden.update(self.every_repo_fields)
        return [
            f"{field.name}_json" if isinstance(field, models.JSONField) else field.name
            for field in self.model._meta.concrete_fields
            if field.name not in hidden
        ]

    def get_readonly_fields(self, request, obj=None):
        return flatten_fieldsets(self.get_fieldsets(request, obj))
