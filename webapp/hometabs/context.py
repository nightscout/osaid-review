from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

from . import store


def _notice(request: HttpRequest) -> str:
    from .views import NOTICE_KEY

    session = getattr(request, "session", None)
    return session.pop(NOTICE_KEY, "") if session is not None else ""


def tabs(request: HttpRequest) -> dict:
    """`tabs`: the person's tabs (hometabs.layout.Layout), worked out only if a page shows them.
    `tab_choices`: the projects and repositories a group can be made of (store.GroupChoices).
    `tabs_notice`: a change to them that could not be made, said once."""
    return {
        "tabs": SimpleLazyObject(lambda: store.layout_for(request)),
        "tab_choices": SimpleLazyObject(lambda: store.group_choices(request)),
        "tabs_notice": SimpleLazyObject(lambda: _notice(request)),
    }
