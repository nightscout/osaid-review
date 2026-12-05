from django.urls import include, path

from registry import views as registry_views

from . import views

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("strategies/", registry_views.strategies, name="strategies"),
    path("accounts/", include("accounts.urls")),
    path("api/v1/", include("api.urls")),
    path("tokens/", include("tokens.urls")),
    path("", include("mcp.urls")),
    path("", include("runs.urls")),
    path("", include("autofill.urls")),
    path("", include("pulls.urls")),
]
