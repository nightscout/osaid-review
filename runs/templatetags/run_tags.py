"""What the pull request pages show of a pull request's tests."""

from django import template

from pulls import text
from pulls.models import PullRequest
from registry.model import Project

from ..models import TestRun

register = template.Library()


@register.simple_tag
def latest_run(pr: PullRequest, project: Project) -> TestRun | None:
    """The newest test of the pull request in the project (any of its strategies)."""
    return (
        TestRun.objects.filter(pull_id=pr.pk, project_key=project.key)
        .select_related("pull")
        .first()
    )


@register.simple_tag
def runs_of(pr: PullRequest) -> list[TestRun]:
    """Every test of the pull request, newest first."""
    return list(TestRun.objects.filter(pull_id=pr.pk).select_related("pull"))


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
