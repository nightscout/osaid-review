"""The signed-in person's tabs, read for a page and saved after a change."""

from django.http import HttpRequest

from accounts.access import project_decisions
from github import GitHubUnavailable
from registry import get_registry

from .layout import Layout, resolve
from .models import TabSettings

CACHE_ATTRIBUTE = "_tab_layout"


def _person(request: HttpRequest):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    return user


def involved(request: HttpRequest) -> set[str] | None:
    """The keys of the projects the person is part of, as the session knows it; None when GitHub
    cannot be asked just now."""
    try:
        decisions = project_decisions(request)
    except GitHubUnavailable:
        return None
    return {key for key, decision in decisions.items() if decision.involved}


def layout_for(request: HttpRequest) -> Layout:
    """The tabs this request's person sees, worked out once per request."""
    cached = getattr(request, CACHE_ATTRIBUTE, None)
    if cached is not None:
        return cached
    registry = get_registry()
    person = _person(request)
    if person is None:
        layout = resolve(registry, nobody=True)
    else:
        row = TabSettings.objects.filter(user=person).only("layout").first()
        layout = resolve(registry, row.layout if row else None, involved(request))
    setattr(request, CACHE_ATTRIBUTE, layout)
    return layout


def save(request: HttpRequest, data: dict) -> None:
    person = _person(request)
    if person is None:
        return
    TabSettings.objects.update_or_create(user=person, defaults={"layout": data})
    if hasattr(request, CACHE_ATTRIBUTE):
        delattr(request, CACHE_ATTRIBUTE)


def reset(request: HttpRequest) -> None:
    """Back to the tabs everyone starts with."""
    person = _person(request)
    if person is not None:
        TabSettings.objects.filter(user=person).delete()
    if hasattr(request, CACHE_ATTRIBUTE):
        delattr(request, CACHE_ATTRIBUTE)
