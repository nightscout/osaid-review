from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

MINE_PATH = "/"  # the home page: the tab the person opens first (Your projects unless changed)
ALL_PATH = "/all/"


def project_path(key: str) -> str:
    return f"/p/{key}/"


def project_bar(request: HttpRequest) -> dict:
    """The entries of the project bar: the tabs the person shows, in their order (hometabs), each
    with its address. With nobody signed in, every tab: Your projects, All projects, then one per
    project whose repositories anyone may read (accounts.repo_access). The page says which is
    current with `project_bar_current` ("mine", "all", a project key, "g:<number>" for one of the
    person's groups)."""
    from hometabs.store import layout_for

    def entries() -> list[dict]:
        return layout_for(request).shown_entries

    return {"project_bar": SimpleLazyObject(entries)}
