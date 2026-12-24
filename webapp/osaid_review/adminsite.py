"""The admin at /admin/: Django's, for staff only, signed in the way everyone is.

Nobody has a password, so the admin has no sign-in form of its own. It stands behind the gate
like every page (accounts.middleware): someone not signed in is sent to GitHub's sign-in and comes
back; someone signed in who is not staff gets a 403 page and no form to try. Staff see what their
permissions allow, and a superuser everything.

The index lists the models by what they are for (SECTIONS), not by the Django app that happens
to hold them, and says who may start tests in each project: the rule GitHub answers and the
groups an administrator fills, side by side (accounts.overview).
"""

from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

# The index and the sidebar, in this order: (title, slug, the models as app_label.ObjectName)
SECTIONS = (
    (
        "People and access",
        "people",
        ("auth.User", "auth.Group", "socialaccount.SocialAccount"),
    ),
    (
        "Tests and reviews",
        "testing",
        ("runs.TestRun", "reviews.AgenticReview", "autofill.Autofill"),
    ),
    (
        "Pull requests",
        "pulls",
        ("pulls.PullRequest", "pulls.Repository", "pulls.ProjectRepo", "pulls.RepositoryName"),
    ),
    (
        "API and MCP",
        "api",
        ("tokens.ApiToken", "tokens.OAuthClient", "tokens.AuthorizationCode"),
    ),
    (
        "Records",
        "records",
        (
            "runs.AuditEvent",
            "admin.LogEntry",
            "housekeeping.Run",
            "housekeeping.Installation",
            "housekeeping.Fact",
            "pulls.GitHubEvent",
        ),
    ),
)


class AdminSite(admin.AdminSite):
    site_header = "osaid-review admin"
    site_title = "osaid-review admin"
    index_title = "Administration"
    site_url = "/"
    enable_nav_sidebar = True

    def login(self, request: HttpRequest, extra_context=None) -> HttpResponse:
        """No form. The gate has already signed the person in, so arriving here means they are
        not staff (or, already staff, followed an old link)."""
        if self.has_permission(request):
            return HttpResponseRedirect(reverse("admin:index", current_app=self.name))
        return render(request, "accounts/not_admin.html", {"title": "Admin"}, status=403)

    def logout(self, request: HttpRequest, extra_context=None) -> HttpResponse:
        """Signing out of the admin is signing out of osaid-review."""
        from accounts.views import sign_out

        return sign_out(request)

    def password_change(self, request: HttpRequest, extra_context=None) -> HttpResponse:
        raise Http404  # nobody has a password to change

    def password_change_done(self, request: HttpRequest, extra_context=None) -> HttpResponse:
        raise Http404

    def get_app_list(self, request: HttpRequest, app_label=None) -> list[dict]:
        apps = super().get_app_list(request, app_label)
        if app_label:
            return apps  # an app's own page (a breadcrumb leads there) keeps Django's grouping
        models = {
            f"{app['app_label']}.{model['object_name']}": model
            for app in apps
            for model in app["models"]
        }
        sections = [
            (title, slug, [models.pop(name) for name in names if name in models])
            for title, slug, names in SECTIONS
        ]
        if models:  # a model nobody placed still shows
            sections.append(("Other", "other", sorted(models.values(), key=lambda m: m["name"])))
        return [
            {
                "name": title,
                "app_label": slug,
                "app_url": found[0]["admin_url"] or "",
                "has_module_perms": True,
                "models": found,
            }
            for title, slug, found in sections
            if found
        ]

    def index(self, request: HttpRequest, extra_context=None) -> HttpResponse:
        from accounts import overview

        context = {"access_overview": overview.projects(request.user), **(extra_context or {})}
        return super().index(request, context)
