"""People in the admin: users, the groups that grant access by hand, the GitHub account behind
each user, and the admin's own log of who changed what.

A user here is a GitHub login and nothing else of the person: no password (sign-in is GitHub's),
no email address, no name. So Django's own user pages, which are mostly about those, are replaced.
"""

# allauth's own admin pages are registered first, so that they can be taken out below
import allauth.account.admin
import allauth.socialaccount.admin  # noqa: F401
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django import forms
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join

from autofill.models import Autofill
from github import GitHubUnavailable, get_gateway
from osaid_review.admin_tools import EMPTY, ReadOnlyAdmin, list_link, object_link, when
from registry import get_registry
from reviews.models import AgenticReview
from runs.models import AuditEvent, TestRun
from tokens.models import ApiToken

from . import access, grants, overview
from .adapter import LOGIN

User = get_user_model()

for _model in (User, Group, SocialAccount, SocialApp, SocialToken, EmailAddress):
    if admin.site.is_registered(_model):
        admin.site.unregister(_model)


def _project_names(keys) -> str:
    registry = get_registry()
    return ", ".join(registry.project(key).name for key in keys)


class AddUserForm(forms.ModelForm):
    """A person who has not signed in yet, by GitHub login, so that they can be put in a group
    (or made staff) beforehand. Their first sign-in with GitHub takes this user over."""

    class Meta:
        model = User
        fields = ("username",)
        labels = {"username": "GitHub login"}
        help_texts = {
            "username": (
                "Exactly as on github.com, without the @. Give the user a group on the next "
                "page: whoever holds this login on GitHub when they first sign in then becomes "
                "this user, with those groups."
            )
        }

    def clean_username(self) -> str:
        login = self.cleaned_data["username"]
        if not LOGIN.fullmatch(login):
            raise forms.ValidationError(
                "A GitHub login is letters, digits and hyphens, at most 39 characters."
            )
        if User.objects.filter(username__iexact=login).exists():
            raise forms.ValidationError("There is already a user with this login.")
        return login


class GrantedFilter(admin.SimpleListFilter):
    title = "administrator's grant"
    parameter_name = "granted"

    def lookups(self, request, model_admin):
        from . import repo_access

        return [
            (p.key, f"{p.name} tests") for p in repo_access.for_request(request).visible_projects()
        ]

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        perm = grants.permission(self.value())
        if perm is None:
            return queryset.none()
        held = queryset.filter(user_permissions=perm) | queryset.filter(groups__permissions=perm)
        return held.distinct()


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = (
        "login",
        "granted",
        "is_staff",
        "is_active",
        "signed_in_with_github",
        "runs",
        when("last_login", "Last sign-in"),
    )
    list_filter = (GrantedFilter, "groups", "is_staff", "is_superuser", "is_active")
    search_fields = ("username",)
    ordering = ("username",)
    filter_horizontal = ("groups", "user_permissions")
    list_per_page = 50
    actions = None

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .prefetch_related("groups__permissions", "user_permissions", "socialaccount_set")
            .annotate(run_total=Count("test_runs", distinct=True))
        )

    # -- the list

    @admin.display(description="GitHub login", ordering="username")
    def login(self, obj) -> str:
        return obj.username

    @admin.display(description="Allowed by hand")
    def granted(self, obj) -> str:
        return _project_names(grants.grants_from_prefetch(obj)) or EMPTY

    @admin.display(description="Has signed in with GitHub", boolean=True)
    def signed_in_with_github(self, obj) -> bool:
        return bool(obj.socialaccount_set.all())

    @admin.display(description="Runs", ordering="run_total")
    def runs(self, obj):
        return list_link(TestRun, obj.run_total, requested_by__id__exact=obj.pk)

    # -- the page

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs["form"] = AddUserForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fieldsets(self, request, obj=None):
        if obj is None:
            return [(None, {"fields": ("username",)})]
        return [
            (None, {"fields": ("login", "github_account", "last_login", "date_joined")}),
            (
                "Access to projects",
                {
                    "fields": ("project_access", "groups"),
                    "description": (
                        "A person may start a project's tests, autofills and agentic reviews "
                        "when GitHub says they pass one of its rules, or when an administrator "
                        "allows it here. Either is enough, and the person is told which one "
                        "let them in."
                    ),
                },
            ),
            (
                "Administration",
                {
                    "fields": ("is_active", "is_staff", "is_superuser", "user_permissions"),
                    "description": (
                        "Staff may open this admin and see what their permissions allow; a "
                        "superuser sees and changes everything in it. Neither lets anyone past "
                        "the sign-in check or start a test."
                    ),
                },
            ),
            ("Activity", {"fields": ("activity",)}),
        ]

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        fields = [
            "login",
            "github_account",
            "last_login",
            "date_joined",
            "project_access",
            "activity",
        ]
        if not request.user.is_superuser:
            # Only a superuser hands out the admin itself, or a permission outside a group
            fields += ["is_staff", "is_superuser", "user_permissions"]
        return fields

    def save_model(self, request, obj, form, change) -> None:
        if not change:
            obj.set_unusable_password()
        super().save_model(request, obj, form, change)

    @admin.display(description="GitHub account")
    def github_account(self, obj) -> str:
        accounts = list(obj.socialaccount_set.all())
        if not accounts and obj.last_login is None:
            return (
                "Has not signed in yet. Once this user is in a group (or is staff), whoever "
                "holds this login on GitHub when they first sign in becomes this user."
            )
        if not accounts:
            return "None: signed in without GitHub (a local user)."
        return format_html_join(
            ", ",
            '<a href="https://github.com/{}" rel="noreferrer">github.com/{}</a> ({})',
            (
                (obj.username, obj.username, object_link(account, f"GitHub id {account.uid}"))
                for account in accounts
            ),
        )

    @admin.display(description="Projects")
    def project_access(self, obj) -> str:
        return render_to_string(
            "admin/accounts/_project_access.html",
            {
                "lines": overview.person(obj),
                "person": obj,
                "check_url": reverse("admin:accounts_user_access", args=[obj.pk]),
            },
        )

    @admin.display(description="What they have done")
    def activity(self, obj) -> str:
        counts = (
            (TestRun, "test runs", {"requested_by__id__exact": obj.pk}),
            (AgenticReview, "agentic reviews", {"requested_by__id__exact": obj.pk}),
            (Autofill, "autofills", {"requested_by__id__exact": obj.pk}),
            (ApiToken, "API and MCP tokens", {"user__id__exact": obj.pk}),
            (AuditEvent, "audit events", {"login": obj.username}),
        )
        return format_html_join(
            " · ",
            "{}",
            (
                (list_link(model, f"{_count(model, query)} {words}", **query),)
                for model, words, query in counts
            ),
        )

    # -- asking GitHub

    def get_urls(self):
        return [
            path(
                "<int:pk>/access/",
                self.admin_site.admin_view(self.access_view),
                name="accounts_user_access",
            ),
            *super().get_urls(),
        ]

    def access_view(self, request, pk: int):
        """What GitHub's rules say about this person now, beside what an administrator granted.
        Asked through the GitHub App alone: an administrator has nobody's GitHub token."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        person = User.objects.filter(pk=pk).first()
        if person is None:
            raise Http404
        gateway = get_gateway()
        answers, down = {}, False
        try:
            for project in get_registry().projects:
                answers[project.key] = access.decide(project, gateway, person.username, None)
        except GitHubUnavailable:
            answers, down = {}, True
        context = {
            **self.admin_site.each_context(request),
            "title": f"{person.username}: access to projects",
            "opts": self.model._meta,
            "person": person,
            "lines": overview.person(person, answers),
            "checked": not down,
            "down": down,
        }
        return TemplateResponse(request, "admin/accounts/user_access.html", context)


def _count(model, query: dict) -> int:
    """How many rows a list's filter (`field__id__exact=`) would show."""
    lookup = {key.replace("__id__exact", "_id"): value for key, value in query.items()}
    return model.objects.filter(**lookup).count()


class MembersWidget(FilteredSelectMultiple):
    """The two-box chooser, wrapped as the admin wraps its own, so its label stays beside it."""

    def render(self, name, value, attrs=None, renderer=None):
        chooser = super().render(name, value, attrs, renderer)
        return format_html('<div class="related-widget-wrapper">{}</div>', chooser)


class GroupForm(forms.ModelForm):
    """A group with its members on the same page: who is in it is what a group is for."""

    users = forms.ModelMultipleChoiceField(
        label="Members",
        queryset=User.objects.order_by("username"),
        required=False,
        widget=MembersWidget("members", is_stacked=False),
        help_text=(
            "A person who has not signed in yet can be added to Users first, by GitHub login."
        ),
    )

    class Meta:
        model = Group
        fields = ("name", "users", "permissions")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["users"].initial = self.instance.user_set.all()


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    form = GroupForm
    list_display = ("name", "allows", "member_count", "members")
    search_fields = ("name",)
    ordering = ("name",)
    filter_horizontal = ("permissions",)
    actions = None

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("permissions", "user_set")

    def get_fieldsets(self, request, obj=None):
        return [
            (None, {"fields": ("name", "what_it_allows") if obj else ("name",)}),
            ("Members", {"fields": ("users",)}),
            (
                "Permissions",
                {
                    "fields": ("permissions",),
                    "description": (
                        'The permissions named "Can start … tests" are the ones that let a '
                        "group's members into a project. The rest are about this admin: which "
                        "of its pages a member who is also staff may see or change."
                    ),
                },
            ),
        ]

    readonly_fields = ("what_it_allows",)

    def _keys(self, obj) -> list[str]:
        ours = grants.content_type().pk
        known = set(get_registry().project_keys)
        keys = [
            perm.codename[len(grants.PREFIX) :]
            for perm in obj.permissions.all()
            if perm.content_type_id == ours and perm.codename.startswith(grants.PREFIX)
        ]
        return sorted(key for key in keys if key in known)

    @admin.display(description="Lets its members start")
    def allows(self, obj) -> str:
        names = _project_names(self._keys(obj))
        return f"{names} tests" if names else EMPTY

    @admin.display(description="What it allows")
    def what_it_allows(self, obj) -> str:
        names = _project_names(self._keys(obj))
        if not names:
            return "Nothing in osaid-review itself: no project's permission is on this group."
        return (
            f"Its members may start {names} tests, autofills and agentic reviews, and sign in, "
            "whatever GitHub's rules say about them. Adding or removing someone takes effect on "
            "their next page."
        )

    @admin.display(description="Members")
    def member_count(self, obj) -> int:
        return len(obj.user_set.all())

    @admin.display(description="Who")
    def members(self, obj) -> str:
        people = sorted(obj.user_set.all(), key=lambda user: user.username.lower())
        if not people:
            return EMPTY
        shown = format_html_join(", ", "{}", ((object_link(user),) for user in people[:8]))
        more = len(people) - 8
        return format_html("{} and {} more", shown, more) if more > 0 else shown

    def save_related(self, request, form, formsets, change) -> None:
        super().save_related(request, form, formsets, change)
        form.instance.user_set.set(form.cleaned_data["users"])


@admin.register(SocialAccount)
class SocialAccountAdmin(ReadOnlyAdmin):
    """The GitHub account a user signs in with: its numeric id and login, and no token."""

    list_display = ("user", "uid", "provider", "last_login", "date_joined")
    search_fields = ("uid", "user__username")
    list_select_related = ("user",)
    fields = ("user", "provider", "uid", "extra_data_json", "last_login", "date_joined")


class ChangedKindFilter(admin.SimpleListFilter):
    """The kinds of record that have been changed here, not every kind there is."""

    title = "kind of record"
    parameter_name = "kind"

    def lookups(self, request, model_admin):
        kinds = ContentType.objects.filter(logentry__isnull=False).distinct()
        return sorted(((kind.pk, kind.name.capitalize()) for kind in kinds), key=lambda k: k[1])

    def queryset(self, request, queryset):
        return queryset.filter(content_type_id=self.value()) if self.value() else queryset


@admin.register(LogEntry)
class LogEntryAdmin(ReadOnlyAdmin):
    """What was changed in this admin, by whom: every group membership and staff flag."""

    needs_every_repo = True

    list_display = ("action_time", "user", "what", "content_type", "object_repr", "change")
    list_filter = ("action_flag", ChangedKindFilter)
    search_fields = ("object_repr", "user__username", "change_message")
    date_hierarchy = "action_time"
    list_select_related = ("user", "content_type")
    fields = ("action_time", "user", "what", "content_type", "object_repr", "object_id", "change")

    @admin.display(description="Action", ordering="action_flag")
    def what(self, obj) -> str:
        return obj.get_action_flag_display()

    @admin.display(description="Change")
    def change(self, obj) -> str:
        return obj.get_change_message() or EMPTY
