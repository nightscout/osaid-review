from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from accounts import repo_access
from accounts.access import project_decisions

from . import describe


@require_safe
def strategies(request: HttpRequest) -> HttpResponse:
    """What is set up: every project and strategy, read from the registry. Nothing to change."""
    viewer = repo_access.for_request(request)
    registry = viewer.registry()  # no project, repository or runner they cannot read
    return render(
        request,
        "registry/strategies.html",
        {
            "title": "Test strategies",
            "projects": describe.project_cards(
                registry, project_decisions(request), lambda name: not viewer.name_hidden(name)
            ),
            "install_url": describe.install_url(),
            "adding_url": describe.docs_url("adding-a-strategy.md"),
        },
    )
