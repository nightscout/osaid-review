"""The strategy picker of a pull request page, as plain objects.

One entry per (project, strategy) that applies to the pull request's repository, across every
project it belongs to, in the order the page lists them, each with the ways it can be run (its
runners) that this server offers. Milestone 5 draws its form from the selected entry and checks
the same facts again on the server.

A runner that starts something needs the person to be allowed to start the project's tests, and
a private repository its machines can read. One that hands out a command needs neither: the
person runs it with their own access. So a person who may only view a project still gets the
command.
"""

from dataclasses import dataclass, replace

from accounts.access import Decision
from registry.describe import minutes_words
from registry.model import Registry, Runner, Strategy
from runs.execution import executes, offered, runs_here
from runs.limits import HERE_BUSY, HERE_FREE, on_this_computer

from .access import applicable, view_only_reason
from .membership import Member, Resolution

START = "Review and start"
SHOW_COMMAND = "Show the command"
CANNOT_START = "You cannot start these tests."


@dataclass(frozen=True)
class RunnerOption:
    key: str
    label: str  # "GitHub Actions"
    runs_on: str
    takes: str  # "usually 30 to 90 minutes", "" when it says nothing
    # For a runner on this computer, which runs one test at a time: "This computer is free" or
    # "Busy: a test is already running on this computer". "" for any other.
    here: str
    usable: bool
    note: str  # why it cannot be used, "" when it can
    starts: bool  # False for one that hands out a command
    help: str = ""
    selected: bool = False

    @property
    def button(self) -> str:
        return START if self.starts else SHOW_COMMAND

    @property
    def busy(self) -> bool:
        return self.here == HERE_BUSY

    @property
    def meta(self) -> str:
        """ "Your Mac · usually 30 to 90 minutes · This computer is free" """
        return " · ".join(part for part in (self.runs_on, self.takes, self.here) if part)

    @property
    def details(self) -> str:
        """The same less the busy words, which the form says in a banner that links to the run."""
        here = "" if self.busy else self.here
        return " · ".join(part for part in (self.runs_on, self.takes, here) if part)


@dataclass(frozen=True)
class Entry:
    project_key: str
    project_name: str
    strategy_key: str  # "" for a project with nothing set up
    label: str
    summary: str
    access: str  # whether this person may start it, in a sentence
    notes: tuple[str, ...]  # why it is disabled, beyond the access line
    can_start: bool
    runners: tuple[RunnerOption, ...] = ()
    selected: bool = False

    @property
    def is_option(self) -> bool:
        return bool(self.strategy_key)

    @property
    def enabled(self) -> bool:
        return self.is_option and any(r.usable for r in self.runners)

    @property
    def usable_runners(self) -> tuple[RunnerOption, ...]:
        return tuple(r for r in self.runners if r.usable)

    @property
    def selected_runner(self) -> RunnerOption | None:
        usable = self.usable_runners
        return next((r for r in usable if r.selected), usable[0] if usable else None)

    @property
    def ways(self) -> str:
        """ "GitHub Actions, This computer or Command to copy" """
        labels = [r.label for r in self.runners]
        if len(labels) < 2:
            return "".join(labels)
        return f"{', '.join(labels[:-1])} or {labels[-1]}"

    @property
    def only_command(self) -> bool:
        """Every runner this person can use hands out a command (so they cannot start one)."""
        usable = self.usable_runners
        return bool(usable) and not any(r.starts for r in usable)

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


def _runner_option(
    strategy: Strategy,
    runner: Runner,
    resolution: Resolution,
    can_start: bool,
    single: bool,
) -> RunnerOption:
    starts = executes(runner)
    note = ""
    if starts and resolution.private and not runner.reads_private(resolution.repo):
        # one way to run: the strategy is what cannot read it
        who = f"The {strategy.label}" if single else runner.label
        note = (
            f"{who} cannot read this private repository, so it cannot test it yet. "
            "Ask the people who run this test to give its machines access."
        )
    elif starts and not can_start:
        note = CANNOT_START
    here = ""
    if starts and runs_here(runner.driver):
        here = HERE_BUSY if on_this_computer() else HERE_FREE
    return RunnerOption(
        key=runner.key,
        label=runner.label,
        runs_on=runner.runs_on,
        takes=f"usually {minutes_words(*runner.typical_minutes)}" if runner.typical_minutes else "",
        here=here,
        usable=not note,
        note=note,
        starts=starts,
        help=runner.help,
    )


def _entry(
    registry: Registry,
    member: Member,
    strategy: Strategy,
    resolution: Resolution,
    decision: Decision | None,
    login: str,
    runner_key: str = "",
) -> Entry:
    project = registry.project(member.project)
    if decision is not None and decision.allowed:
        can_start = True
        access = f"You can start this: {decision.reason}"
    else:
        can_start = False
        access = f"View only. {view_only_reason(decision, member, resolution.repo, login)}"
    on_offer = [runner for runner in strategy.runners if offered(runner)]
    runners = [
        _runner_option(strategy, runner, resolution, can_start, len(on_offer) == 1)
        for runner in on_offer
    ]
    chosen = next((r for r in runners if r.usable and r.key == runner_key), None)
    chosen = chosen or next((r for r in runners if r.usable), None)
    runners = [replace(r, selected=True) if r is chosen else r for r in runners]
    notes = tuple(r.note for r in runners if r.note and r.note != CANNOT_START)
    if can_start is False and chosen is not None and not chosen.starts:
        access += " You can still copy the command and run it yourself."
    return Entry(
        project_key=project.key,
        project_name=project.name,
        strategy_key=strategy.key,
        label=strategy.label,
        summary=strategy.summary,
        access=access,
        notes=notes,
        can_start=can_start,
        runners=tuple(runners),
    )


def build(
    registry: Registry,
    resolution: Resolution,
    decisions: dict[str, Decision],
    login: str,
    context_project: str | None = None,
    selected: str | None = None,
    runner: str = "",
) -> Picker:
    """The picker for a pull request in the repository `resolution` describes, for `login`.

    The context project's entries come first and its first startable one is selected (when it
    has none, the first startable entry of any project; when nothing can be started, the first
    that gives a command, by the same order). When no strategy applies at all there
    are no entries, and the page says so instead of drawing a picker.

    `selected` ("project/strategy", or "project.strategy") asks for one entry, which is used when
    it exists and can be started; `runner` asks for one of its runners."""
    members = sorted(resolution.members, key=lambda m: m.project != context_project)
    entries: list[Entry] = []
    for member in members:
        project = registry.project(member.project)
        strategies = applicable(project, member)
        entries += [
            _entry(registry, member, s, resolution, decisions.get(project.key), login, runner)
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
                    access="",
                    notes=(),
                    can_start=False,
                )
            )
    if not any(e.is_option for e in entries):
        return Picker(())
    wanted = (selected or "").replace(".", "/", 1)
    first = next((e for e in entries if e.enabled and e.value == wanted), None)
    # one the person can start comes before one that only gives a command
    for usable in (lambda e: e.enabled and not e.only_command, lambda e: e.enabled):
        first = first or next(
            (e for e in entries if usable(e) and e.project_key == context_project), None
        )
        first = first or next((e for e in entries if usable(e)), None)
    return Picker(tuple(replace(e, selected=True) if e is first else e for e in entries))
