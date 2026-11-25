from django.urls import include, path
from django.views.generic import TemplateView

from registry import views as registry_views

from . import views


def placeholder(title: str, milestone: int) -> TemplateView:
    return TemplateView.as_view(
        template_name="placeholder.html", extra_context={"title": title, "milestone": milestone}
    )


# Later milestones replace the placeholder with the real screen
urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("runs/", placeholder("Runs", 5), name="runs"),
    path("strategies/", registry_views.strategies, name="strategies"),
    path("accounts/", include("accounts.urls")),
    path("", include("pulls.urls")),
]
