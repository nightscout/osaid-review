"""The strategy picker of a pull request page, as plain objects.

One entry per (project, strategy) that applies to the pull request's repository, across every
project it belongs to, in the order the page lists them. Milestone 5 draws its form from the
selected entry and checks the same facts again on the server.
"""

from dataclasses import dataclass, replace

from accounts.access import Decision
from registry.describe import minutes_words
from registry.model import Registry, Strategy, same_repo
from runs.limits import active_count

from .access import applicable, view_only_reason
from .membership import Member, Resolution


def slots_in_use(project_key: str, strategy_key: str) -> int:
    """How many runs of the strategy are active (starting, queued or in progress)."""
    return active_count(project_key, strategy_key)


@dataclass(frozen=True)
class Entry:
    project_key: str
    project_name: str
    strategy_key: str  # "" for a project with nothing set up
    label: str
    summary: str
    runs_on: str
    takes: str
    slots: str
    access: str  # whether this person may start it, in a sentence
    notes: tuple[str, ...]  # why it is disabled, beyond the access line
    can_start: bool
    private_readable: bool
    selected: bool = False

    @property
    def is_option(self) -> bool:
        return bool(self.strategy_key)

    @property
    def enabled(self) -> bool:
        return self.is_option and self.can_start and self.private_readable

    @property
    def value(self) -> str:
        return f"{self.project_key}/{self.strategy_key}"

    @property
    def dom_id(self) -> str:
        return f"s-{self.project_key}-{self.strategy_key or 'none'}"

    @property
    def title(self) -> str:
        return f"{self.project_name} · {self.label}"

    @property
    def nothing_set_up(self) -> str:
        return f"No test is set up for {self.project_name} yet."


@dataclass(frozen=True)
class Picker:
    entries: tuple[Entry, ...]

    @property
    def has_options(self) -> bool:
        return any(e.is_option for e in self.entries)

    @property
    def single(self) -> bool:
        """One strategy, which the person can start: nothing to choose, so the page shows it at
        the top of its form instead of as a choice."""
        options = [e for e in self.entries if e.is_option]
        return len(options) == 1 and options[0].enabled

    @property
    def unset(self) -> tuple[Entry, ...]:
        """The projects listing the repository that have no strategy yet."""
        return tuple(e for e in self.entries if not e.is_option)

    @property
    def selected(self) -> Entry | None:
        return next((e for e in self.entries if e.selected), None)


def reads_private(strategy: Strategy, repo: str) -> bool:
    return any(same_repo(repo, listed) for listed in strategy.can_read_private)


def _entry(
    registry: Registry,
    member: Member,
    strategy: Strategy,
    resolution: Resolution,
    decision: Decision | None,
    login: str,
) -> Entry:
    project = registry.project(member.project)
    if decision is not None and decision.allowed:
        can_start = True
        access = f"You can start this: {decision.reason}"
    else:
        can_start = False
        access = f"View only. {view_only_reason(decision, member, resolution.repo, login)}"
    readable = not resolution.private or reads_private(strategy, resolution.repo)
    notes = ()
    if not readable:
        notes = (
            f"The {strategy.label} cannot read this private repository, so it cannot test it "
            "yet. Ask the people who run that strategy to give its machines access.",
        )
    return Entry(
        project_key=project.key,
        project_name=project.name,
        strategy_key=strategy.key,
        label=strategy.label,
        summary=strategy.summary,
        runs_on=strategy.runs_on,
        takes=f"usually {minutes_words(*strategy.typical_minutes)}",
        slots=f"{slots_in_use(project.key, strategy.key)} of {strategy.max_active} slots in use",
        access=access,
        notes=notes,
        can_start=can_start,
        private_readable=readable,
    )


def build(
    registry: Registry,
    resolution: Resolution,
    decisions: dict[str, Decision],
    login: str,
    context_project: str | None = None,
    selected: str | None = None,
) -> Picker:
    """The picker for a pull request in the repository `resolution` describes, for `login`.

    The context project's entries come first and its first startable one is selected (when it
    has none, the first startable entry of any project). When no strategy applies at all there
    are no entries, and the page says so instead of drawing a picker.

    `selected` ("project/strategy", or "project.strategy") asks for one entry, which is used when
    it exists and can be started."""
    members = sorted(resolution.members, key=lambda m: m.project != context_project)
    entries: list[Entry] = []
    for member in members:
        project = registry.project(member.project)
        strategies = applicable(project, member)
        entries += [
            _entry(registry, member, s, resolution, decisions.get(project.key), login)
            for s in strategies
        ]
        if not strategies:
            entries.append(
                Entry(
                    project_key=project.key,
                    project_name=project.name,
                    strategy_key="",
                    label="",
                    summary="",
                    runs_on="",
                    takes="",
                    slots="",
                    access="",
                    notes=(),
                    can_start=False,
                    private_readable=True,
                )
            )
    if not any(e.is_option for e in entries):
        return Picker(())
    wanted = (selected or "").replace(".", "/", 1)
    first = next((e for e in entries if e.enabled and e.value == wanted), None)
    first = first or next(
        (e for e in entries if e.enabled and e.project_key == context_project), None
    )
    first = first or next((e for e in entries if e.enabled), None)
    return Picker(tuple(replace(e, selected=True) if e is first else e for e in entries))
