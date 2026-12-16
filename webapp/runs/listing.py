"""The list of every run (`/runs/`): who started what, newest first, with filters.

The filters are GET parameters and change only what is listed. Nothing here edits or deletes a
run.

    who      "" (everyone's runs) or "mine" (the signed-in person's)
    project  "" (all), a project key, or "project/strategy" for one strategy
    state    any (default) | active | finished | failed | cancelled

State filters are defined on the two real fields, never on the label:

    active     starting, queued or running
    finished   completed and every step succeeded (says nothing about the pull request)
    failed     completed with a failure or a timeout, or the request to start was refused
    cancelled  completed with the conclusion "cancelled"
"""

from dataclasses import dataclass

from django.db.models import Q, QuerySet

from registry import get_registry

from .models import ACTIVE_STATES, COMPLETED, START_FAILED, TestRun

PAGE_SIZE = 50

STATE_CHOICES = (
    ("any", "Any state"),
    ("active", "Active"),
    ("finished", "Finished"),
    ("failed", "Failed"),
    ("cancelled", "Cancelled"),
)
WHO_CHOICES = (("", "Everyone's runs"), ("mine", "My runs"))


@dataclass(frozen=True)
class Filters:
    who: str = ""
    project: str = ""
    state: str = "any"

    @classmethod
    def from_query(cls, query) -> "Filters":
        who = query.get("who", "")
        state = query.get("state", "any")
        return cls(
            who=who if who == "mine" else "",
            project=query.get("project", "")[:200],
            state=state if state in dict(STATE_CHOICES) else "any",
        )

    @property
    def active(self) -> bool:
        return bool(self.who or self.project or self.state != "any")

    def query(self) -> dict[str, str]:
        """The parameters that are set, to carry to the next page."""
        found = {}
        if self.who:
            found["who"] = self.who
        if self.project:
            found["project"] = self.project
        if self.state != "any":
            found["state"] = self.state
        return found


def apply(runs: QuerySet[TestRun], filters: Filters, user) -> QuerySet[TestRun]:
    if filters.who == "mine":
        runs = runs.filter(requested_by=user)
    if filters.project:
        project, _, strategy = filters.project.partition("/")
        runs = runs.filter(project_key=project)
        if strategy:
            runs = runs.filter(strategy_key=strategy)
    match filters.state:
        case "active":
            runs = runs.filter(state__in=ACTIVE_STATES)
        case "finished":
            runs = runs.filter(state=COMPLETED, conclusion="success")
        case "failed":
            runs = runs.filter(
                Q(state=START_FAILED) | Q(state=COMPLETED, conclusion__in=("failure", "timed_out"))
            )
        case "cancelled":
            runs = runs.filter(state=COMPLETED, conclusion="cancelled")
    return runs


def project_options(
    hidden: frozenset[str] = frozenset(),
    hidden_strategies: frozenset[tuple[str, str]] = frozenset(),
) -> list[tuple[str, str]]:
    """(value, label) for the project filter: every project and strategy in the registry and
    every one a saved run names, so a strategy that has since been retired can still be asked
    for (marked "retired"). Leaves out the projects in `hidden`, and the (project, strategy)
    pairs in `hidden_strategies` (accounts.repo_access)."""
    registry = get_registry()
    found: dict[str, str] = {}
    for project in registry.projects:
        if project.key in hidden:
            continue
        found[project.key] = project.name
        for strategy in project.strategies:
            if (project.key, strategy.key) not in hidden_strategies:
                found[f"{project.key}/{strategy.key}"] = f"{project.name} · {strategy.label}"
    pairs = TestRun.objects.order_by().values_list("project_key", "strategy_key").distinct()
    for project_key, strategy_key in pairs:
        value = f"{project_key}/{strategy_key}"
        if value in found or project_key in hidden:
            continue
        if (project_key, strategy_key) in hidden_strategies:
            continue
        newest = TestRun.objects.filter(project_key=project_key, strategy_key=strategy_key).first()
        snapshot = newest.snapshot if newest else {}
        name = snapshot.get("project_name", project_key)
        found.setdefault(project_key, name)
        found[value] = f"{name} \u00b7 {snapshot.get('label', strategy_key)} (retired)"
    return sorted(found.items(), key=lambda item: (item[0].split("/")[0], "/" in item[0], item[1]))
