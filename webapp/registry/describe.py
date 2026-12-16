"""The registry in words, for the Test strategies page. Plain data out, no HTML: the template
escapes everything."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from .model import Project, Registry, Runner, Strategy

PERMISSION_WORDS = {
    "write": "write access",
    "triage": "triage access",
    "maintain": "maintain access",
    "admin": "admin access",
}
# The words for the machine-readable outputs, in the order the page lists them
CAPABILITY_WORDS = (("steps", "Live steps"), ("cancel", "cancel"))
PROVIDES_WORDS = (
    ("verdict", "verdict"),
    ("summary", "summary"),
    ("report", "report"),
    ("comment", "comment text"),
)
HERE_LIMIT = "One at a time on this computer"


@dataclass(frozen=True)
class RuleWords:
    """A rule as `lead` + `before` + `subject` (shown as code), e.g. "Members of the team " and
    the slug. `lead` joins it to the rule before it."""

    lead: str
    before: str
    subject: str


@dataclass(frozen=True)
class Item:
    """One entry of a list shown inline, with the text that follows it."""

    text: str
    after: str


def listed(items: tuple[str, ...]) -> tuple[Item, ...]:
    """The entries of an inline list, each knowing its separator, so a template needs no
    counter."""
    return tuple(
        Item(text, ", " if index < len(items) - 1 else "") for index, text in enumerate(items)
    )


@dataclass(frozen=True)
class Part:
    """A piece of a sentence: words, or a repository (`repo`, the full name) the page shows by its
    name."""

    text: str
    repo: str = ""


@dataclass(frozen=True)
class RunnerCard:
    """One way to run a strategy, in words."""

    key: str
    label: str
    runs_on: str
    takes: str  # "" for a runner that starts nothing
    # "6 per person per day" ("every 6 hours" when its window is not a day), with "One at a time
    # on this computer · " before it for a runner here; "" for a runner that starts nothing
    limits: str
    live: str  # what it shows while running: "Live steps · cancel", ""
    help: str
    starts: bool
    offered: bool  # whether this server offers it (a run on this computer may be off)
    private: tuple[Item, ...]


@dataclass(frozen=True)
class StrategyCard:
    key: str
    label: str
    summary: str
    applies_to: tuple[Part, ...]
    gives: str
    runners: tuple[RunnerCard, ...]


@dataclass(frozen=True)
class ProjectCard:
    key: str
    name: str
    can_start: bool
    # Why, in a sentence; cannot_check when a rule could not be evaluated
    reason: str
    cannot_check: bool
    root: str
    finds_submodules: bool
    # The owner whose every repository it lists (discover = "org"), else ""
    finds_owner: str
    extra_repos: tuple[Item, ...]
    rules: tuple[RuleWords, ...]
    forks_sentence: str
    strategies: tuple[StrategyCard, ...]


def _capitalised(text: str) -> str:
    return text[:1].upper() + text[1:]


def rule_words(project: Project) -> tuple[RuleWords, ...]:
    words = []
    for rule in project.access:
        lead = " or " if words else ""
        if rule.team:
            words.append(RuleWords(lead, "Members of the team ", rule.team))
        else:
            level = PERMISSION_WORDS[rule.permission or "write"]
            words.append(RuleWords(lead, f"People with {level} to ", rule.repo or project.root))
    return tuple(words)


def has_one_repository(project: Project) -> bool:
    return project.discover == "none" and not project.extra_repos


def minutes_words(least: int, most: int) -> str:
    """ "30 to 90 minutes", or "5 minutes" when the strategy always takes about the same."""
    if least == most:
        return f"{least} minute{'' if least == 1 else 's'}"
    return f"{least} to {most} minutes"


def forks_sentence(project: Project) -> str:
    many = not has_one_repository(project)
    if project.forks:
        which = "any of these" if many else "this"
        return (
            f"A fork of {which} counts as {project.name}. Access is still decided on the original."
        )
    which = "these repositories" if many else "this repository"
    return f"Pull requests in forks of {which} are not offered for testing."


def applies_to_words(
    project: Project, strategy: Strategy, shown: Callable[[str], bool] = lambda name: True
) -> tuple[Part, ...]:
    """Which repositories a strategy applies to, as a sentence whose repositories are named in
    full, for the page to show as names. A repository `shown` says no to is left out."""
    clauses: list[tuple[Part, ...]] = []
    only_repos = tuple(repo for repo in strategy.only_repos if shown(repo))
    if only_repos:
        named: list[Part] = [Part("only ")]
        for index, repo in enumerate(only_repos):
            named += [Part(", ")] if index else []
            named.append(Part(repo, repo))
        clauses.append(tuple(named))
    roles = set(strategy.only_roles)
    if roles == {"root"}:
        clauses.append((Part("only the main repository, "), Part(project.root, project.root)))
    elif roles == {"other"}:
        clauses.append((Part("only the repositories other than the main one"),))
    if not clauses:
        return (Part(f"Every {project.name} repository"),)
    parts: list[Part] = []
    for index, clause in enumerate(clauses):
        parts += [Part(", and ")] if index else []
        parts += clause
    first = parts[0]
    return (Part(_capitalised(first.text), first.repo), *parts[1:])


def gives_words(strategy: Strategy) -> str:
    """What a finished run of the strategy reports (its result adapter's outputs)."""
    # Imported here: the table is filled in by importing the shipped adapters
    import adapters

    provides = adapters.get_adapter(strategy.result).provides
    words = [text for key, text in PROVIDES_WORDS if key in provides]
    if not words:
        return "Only whether the run finished"
    return " · ".join([_capitalised(words[0]), *words[1:]])


def runner_card(runner: Runner, shown: Callable[[str], bool] = lambda name: True) -> RunnerCard:
    # Imported here: the table is filled in by importing the shipped drivers
    import drivers
    from runs.execution import offered

    driver = drivers.get_driver(runner.driver)
    starts = bool(getattr(driver, "executes", True))
    live = [text for key, text in CAPABILITY_WORDS if key in driver.capabilities]
    limits = ""
    if starts:
        # how many run at once is not the runner's to say (runs/limits.py): GitHub queues its
        # runs, and this computer runs one test at a time
        per_person = f"{runner.max_per_user} per person {runner.per_window}"
        limits = (
            f"{HERE_LIMIT} · {per_person}" if getattr(driver, "runs_here", False) else per_person
        )
    return RunnerCard(
        key=runner.key,
        label=runner.label,
        runs_on=runner.runs_on,
        takes=minutes_words(*runner.typical_minutes) if runner.typical_minutes else "",
        limits=limits,
        live=" · ".join([_capitalised(live[0]), *live[1:]]) if live else "",
        help=runner.help,
        starts=starts,
        offered=offered(runner),
        private=listed(tuple(name for name in runner.can_read_private if shown(name))),
    )


def strategy_card(
    project: Project, strategy: Strategy, shown: Callable[[str], bool] = lambda name: True
) -> StrategyCard:
    return StrategyCard(
        key=strategy.key,
        label=strategy.label,
        summary=strategy.summary,
        applies_to=applies_to_words(project, strategy, shown),
        gives=gives_words(strategy),
        runners=tuple(runner_card(r, shown) for r in strategy.runners),
    )


def access_words(decision: Any) -> str:
    """A decision (see accounts.access) as a sentence."""
    if decision is None:
        return ""
    return _capitalised(decision.reason) + "." if decision.allowed else decision.reason


def project_cards(
    registry: Registry,
    decisions: Mapping[str, Any],
    shown: Callable[[str], bool] = lambda name: True,
) -> list[ProjectCard]:
    """The cards, with each project's access decision (an object with allowed, reason and
    cannot_check) for the person looking; a project with none is View only. A repository
    `shown` says no to (one the person cannot read: accounts.repo_access) is left out."""
    return [
        ProjectCard(
            key=p.key,
            name=p.name,
            can_start=bool(decisions.get(p.key) and decisions[p.key].allowed),
            reason=access_words(decisions.get(p.key)),
            cannot_check=bool(decisions.get(p.key) and decisions[p.key].cannot_check),
            root=p.root,
            finds_submodules=p.discover == "gitmodules",
            finds_owner=p.root.split("/", 1)[0] if p.discover == "org" else "",
            extra_repos=listed(tuple(name for name in p.extra_repos if shown(name))),
            rules=rule_words(p),
            forks_sentence=forks_sentence(p),
            strategies=tuple(strategy_card(p, s, shown) for s in p.strategies),
        )
        for p in registry.projects
    ]


def install_url() -> str:
    return f"https://github.com/apps/{settings.GITHUB_APP_SLUG}/installations/new"


def docs_url(page: str) -> str:
    return settings.DOCS_BASE_URL.rstrip("/") + "/" + page
