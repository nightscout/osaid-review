from django.http import HttpRequest

from . import get_registry

MINE_PATH = "/"  # your projects: the home page
ALL_PATH = "/all/"


def project_path(key: str) -> str:
    return f"/p/{key}/"


def project_bar(request: HttpRequest) -> dict:
    """The entries of the project bar: yours (the projects you may start tests in, the home
    page), all projects, then one per project. The page says which is current with
    `project_bar_current` ("mine", "all", a project key)."""
    entries = [
        {"id": "mine", "label": "Your projects", "path": MINE_PATH},
        {"id": "all", "label": "All projects", "path": ALL_PATH},
    ]
    entries += [
        {"id": p.key, "label": p.name, "path": project_path(p.key)} for p in get_registry().projects
    ]
    return {"project_bar": entries}
