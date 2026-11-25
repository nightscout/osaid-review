from django.conf import settings
from django.http import HttpRequest

from github.fixtures import outage_active
from osaid_review.localmode import AUTO_SIGN_IN_MODES, label_for

from .local_users import load_local_users


def local_mode(request: HttpRequest) -> dict:
    """Template values for the local-mode strip and the footer's user switcher. Real sign-in is
    a local mode with the strip and without the switcher: GitHub says who people are."""
    mode = settings.LOCAL_MODE
    if not mode:
        return {"local_mode": None, "local_switcher": False}
    context = {
        "local_mode": mode,
        "local_mode_label": label_for(mode, bool(getattr(settings, "LOCAL_REAL_RUNS", False))),
        "local_switcher": mode in AUTO_SIGN_IN_MODES,
    }
    if context["local_switcher"]:
        context |= {"local_users": load_local_users(), "github_outage": outage_active()}
    return context
