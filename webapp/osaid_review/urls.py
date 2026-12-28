from django.contrib import admin
from django.urls import include, path

from accounts import views as accounts_views
from pulls import webhook
from registry import views as registry_views

from . import views

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("favicon.ico", accounts_views.favicon, name="favicon"),
    path("webhooks/github", webhook.receive, name="github_webhook"),
    # Behind the gate like every page, and for staff only (osaid_review.adminsite)
    path("admin/", admin.site.urls),
    path("strategies/", registry_views.strategies, name="strategies"),
    path("accounts/", include("accounts.urls")),
    path("api/v1/", include("api.urls")),
    path("tokens/", include("tokens.urls")),
    path("", include("mcp.urls")),
    path("", include("publicruns.urls")),
    path("", include("runs.urls")),
    path("", include("autofill.urls")),
    path("", include("reviews.urls")),
    path("", include("hometabs.urls")),
    path("", include("pulls.urls")),
    # GitHub's addresses on this server (github.com/owner/repo/pull/1 → /owner/repo/pull/1).
    # Last, so that every route above wins; they never take a first segment the app uses.
    path("", include("pulls.github_urls")),
]
