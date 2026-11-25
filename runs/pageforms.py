"""The forms a pull request page draws: one for each strategy the person can start, each with
its limits. The page shows the selected one and swaps (in JavaScript) when the picker changes."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pulls.picker import Entry, Picker
from registry.model import Registry

from . import limits
from .forms import StrategyForm


@dataclass(frozen=True)
class Bound:
    """Data sent to one entry's form, to draw it again with the person's choices."""

    value: str  # the entry's value: "project/strategy"
    data: Mapping[str, Any]
    show_errors: bool = True


@dataclass(frozen=True)
class OptionForm:
    entry: Entry
    form: StrategyForm
    limits: limits.LimitStatus


def option_forms(
    user: Any, registry: Registry, picker: Picker | None, resolution, bound: Bound | None = None
) -> list[OptionForm]:
    """A form for each entry of the picker that can be started. A fork's form is drawn for the
    repository it counts as: its fields and choices follow the original's."""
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
        found.append(OptionForm(entry, form, limits.status(user, strategy)))
    return found
