from django.http import HttpRequest

from . import get_registry

# The pages these paths lead to arrive in milestone 4
ALL_PATH = "/"
MINE_PATH = "/mine/"


def project_path(key: str) -> str:
    return f"/p/{key}/"


def project_bar(request: HttpRequest) -> dict:
    """The entries of the project bar: all projects, one per project, then your repositories.
    The page says which is current with `project_bar_current` ("all", a project key, "mine")."""
    entries = [{"id": "all", "label": "All projects", "path": ALL_PATH}]
    entries += [
        {"id": p.key, "label": p.name, "path": project_path(p.key)} for p in get_registry().projects
    ]
    entries.append({"id": "mine", "label": "Your repositories", "path": MINE_PATH})
    return {"project_bar": entries}
