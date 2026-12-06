"""A warning at start-up (runserver, migrate, `manage.py check`) when a static tool agentic review
runs is missing, so it is noticed before a review says "not run"."""

from django.core import checks

from . import tools


@checks.register()
def review_tools(app_configs=None, **kwargs):
    lacking = tools.missing()
    if not lacking:
        return []
    return [
        checks.Warning(
            f"Agentic review will report these as not run: {', '.join(lacking)}.",
            hint="Run `python deploy/tools/install.py` (the image does, while it is built).",
            id="reviews.W001",
        )
    ]
