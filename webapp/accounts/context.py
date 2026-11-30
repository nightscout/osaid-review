from django.conf import settings
from django.http import HttpRequest

from github.fixtures import outage_active
from github.personal import signs_in_as_gh
from osaid_review.localmode import AUTO_SIGN_IN_MODES, LABELS

from .local_users import load_local_users


def local_mode(request: HttpRequest) -> dict:
    """Template values for the local-mode strip and the footer's user switcher. Every local mode
    has the strip, which names it, and says so where starting a test starts a real run (every
    mode with real GitHub data). Real sign-in has no switcher: GitHub says who people are, as it
    does signed in as the GitHub CLI's account (./run_local_gh.sh)."""
    mode = settings.LOCAL_MODE
    if not mode:
        return {
            "local_mode": None,
            "local_strip": False,
            "local_switcher": False,
            "local_gh_identity": False,
        }
    gh = signs_in_as_gh()
    context = {
        "local_mode": mode,
        "local_mode_label": LABELS[mode],
        "local_strip": True,
        "local_switcher": mode in AUTO_SIGN_IN_MODES and not gh,
        "local_gh_identity": gh,
    }
    if context["local_switcher"]:
        context |= {"local_users": load_local_users(), "github_outage": outage_active()}
    return context
