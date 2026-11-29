from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from accounts.access import project_decisions

from . import describe, get_registry, repo_names


@require_safe
def strategies(request: HttpRequest) -> HttpResponse:
    """What is set up: every project and strategy, read from the registry. Nothing to change."""
    registry = get_registry()
    return render(
        request,
        "registry/strategies.html",
        {
            "title": "Test strategies",
            "projects": describe.project_cards(registry, project_decisions(request)),
            "repo_clash": repo_names.clashing(describe.repos_on_page(registry.projects)),
            "install_url": describe.install_url(),
            "adding_url": describe.docs_url("adding-a-strategy.md"),
        },
    )
