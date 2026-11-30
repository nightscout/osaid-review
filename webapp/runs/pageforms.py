"""The form a pull request's test page draws for one strategy, with the limits of each runner
that starts something. Inside the form the page shows the selected runner's details (and swaps
them, in JavaScript, when another is chosen). An autofilled form also carries, for each field,
why the agent chose its value."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from pulls.picker import Entry, Picker, RunnerOption
from registry.model import Registry

from . import limits
from .forms import Row, StrategyForm


@dataclass(frozen=True)
class Bound:
    """Data sent to one entry's form, to draw it again with the person's choices."""

    value: str  # the entry's value: "project/strategy"
    data: Mapping[str, Any]
    show_errors: bool = True


@dataclass(frozen=True)
class RunnerChoice:
    """A runner in a form: what the picker knows of it, and its limits when it starts runs."""

    option: RunnerOption
    limits: limits.LimitStatus | None
    selected: bool

    @property
    def blocked(self) -> str:
        return self.limits.blocked if self.limits else ""


@dataclass(frozen=True)
class OptionForm:
    entry: Entry
    form: StrategyForm
    runners: tuple[RunnerChoice, ...]
    reasons: Mapping[str, str] = field(default_factory=dict)  # input -> the autofill's reason

    @property
    def rows(self) -> list[Row]:
        return [
            replace(row, reason=str(self.reasons.get(row.field.input, "")))
            for row in self.form.rows
        ]

    @property
    def selected(self) -> RunnerChoice | None:
        return next((r for r in self.runners if r.selected), None)

    @property
    def fixed_runner(self) -> RunnerChoice | None:
        """The only runner, when there is nothing to choose."""
        return self.runners[0] if len(self.runners) == 1 else None

    @property
    def button_labels(self) -> str:
        """runner key -> the button's words, as JSON for the page's script."""
        return json.dumps({r.option.key: r.option.button for r in self.runners})

    @property
    def blocked_keys(self) -> str:
        """The runners whose limits are reached, space-separated, for the page's script."""
        return " ".join(r.option.key for r in self.runners if r.blocked)


def option_forms(
    user: Any,
    registry: Registry,
    picker: Picker | None,
    resolution,
    bound: Bound | None = None,
    reasons: Mapping[str, str] | None = None,
) -> list[OptionForm]:
    """A form for each entry of the picker that can be started. A fork's form is drawn for the
    repository it counts as: its fields and choices follow the original's. `reasons` go with
    the bound entry's form."""
    if picker is None:
        return []
    found = []
    for entry in picker.entries:
        if not entry.enabled:
            continue
        member = resolution.member(entry.project_key)
        strategy = registry.project(entry.project_key).strategy(entry.strategy_key)
        mine = bound is not None and bound.value == entry.value
        form = StrategyForm(
            strategy,
            member.counts_as,
            member.role,
            data=bound.data if mine else None,
            show_errors=bound.show_errors if mine else True,
        )
        chosen = entry.selected_runner
        if mine and bound.data.get("runner"):
            asked = bound.data.get("runner")
            chosen = next((r for r in entry.usable_runners if r.key == asked), chosen)
        choices = tuple(
            RunnerChoice(
                option,
                limits.status(user, strategy, strategy.runner(option.key))
                if option.starts
                else None,
                option is chosen,
            )
            for option in entry.usable_runners
        )
        found.append(OptionForm(entry, form, choices, dict(reasons or {}) if mine else {}))
    return found
