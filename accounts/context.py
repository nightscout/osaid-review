from django.conf import settings
from django.http import HttpRequest

from github.fixtures import outage_active
from osaid_review.localmode import LABELS

from .local_users import load_local_users


def local_mode(request: HttpRequest) -> dict:
    """Template values for the local-mode strip and the footer's user switcher."""
    mode = settings.LOCAL_MODE
    if not mode:
        return {"local_mode": None}
    return {
        "local_mode": mode,
        "local_mode_label": LABELS[mode],
        "local_users": load_local_users(),
        "github_outage": outage_active(),
    }
