"""What the pages show of a pull request's tests, and the small words around runs."""

import html

from django import template
from django.utils import timezone

from accounts import repo_access
from pulls import text
from pulls.models import PullRequest
from registry import get_registry
from registry.model import Project

from .. import sync
from ..models import TestRun

register = template.Library()


@register.simple_tag(takes_context=True)
def latest_run(context, pr: PullRequest, project: Project) -> TestRun | None:
    """The newest test of the pull request in the project (any of its strategies). A run still
    active is checked first if what is saved is old (a list checks a few runs per request)."""
    run = (
        TestRun.objects.filter(pull_id=pr.pk, project_key=project.key)
        .select_related("pull")
        .first()
    )
    if run is not None:
        sync.follow_active([run], context.get("request"))
    return run


@register.simple_tag(takes_context=True)
def runs_of(context, pr: PullRequest) -> list[TestRun]:
    """Every test of the pull request, newest first."""
    runs = TestRun.objects.filter(pull_id=pr.pk).select_related("pull")
    runs = list(repo_access.current().visible(runs, project="project_key", strategy="strategy_key"))
    sync.follow_active(runs, context.get("request"))
    return runs


@register.filter
def ago(moment) -> str:
    """ "3 hours ago", "just now"."""
    return text.ago(moment) if moment else ""


@register.filter
def minutes_seconds(value) -> str:
    """Seconds as "0:04" or "17:40"; nothing when there is no number."""
    if value is None or value == "":
        return ""
    total = max(0, int(value))
    return f"{total // 60}:{total % 60:02d}"


@register.filter
def took(value) -> str:
    """How long something took, in seconds: "48 s", "19 min", "1 h 08 min"; nothing when it is
    not known."""
    if value is None or value == "":
        return ""
    total = max(0, int(value))
    if total < 60:
        return f"{total} s"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


@register.filter
def since(moment) -> str:
    """How long ago, as a duration without "ago": "3 minutes", "1 hour"."""
    if not moment:
        return ""
    seconds = max(0, int((timezone.now() - moment).total_seconds()))
    if seconds < 60:
        return "under a minute"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    hours = minutes // 60
    return f"{hours} hour{'' if hours == 1 else 's'}"


def strategy_exists(project_key: str, strategy_key: str) -> bool:
    try:
        get_registry().project(project_key).strategy(strategy_key)
    except KeyError:
        return False
    return True


@register.filter
def retired(run: TestRun) -> bool:
    """Whether the strategy this run ran under is gone from the registry."""
    return not strategy_exists(run.project_key, run.strategy_key)


@register.filter
def as_github_shows(markdown: str) -> str:
    """A comment written for GitHub, for reading on the page: its character references
    (`&#x27;`, `&amp;`) as the characters GitHub shows for them. Plain text, so the page escapes it
    like any other untrusted text; the Copy button still gives the comment exactly as written."""
    return html.unescape(markdown or "")
