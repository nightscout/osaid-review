"""The form of a strategy, drawn from its declared fields.

One Django form per strategy, for the role of the repository being tested (a field or a choice
the strategy limits to some repositories is left out). Field type decides the widget:

    text    a textarea with a maximum length
    choice  radio buttons, only the choices visible for this repository and role
    bool    a checkbox
    number  a number input with its minimum and maximum
    branch  a text input that takes the registry's branch pattern

`show_if` hides a field until another has a given value. The page does that live in
static/js/app.js; the server applies it again here, so a value for a hidden field is dropped
whatever the request says. Nothing the form does lets a request name an input the strategy did
not declare: only the declared fields are read.

What goes to the backend (`inputs`) leaves out every value equal to its field's default, and
every text or branch field left blank, so the backend's own defaults stay the source of truth. A
choice whose declared default is not offered for the repository (`except_repos`, `only_repos`)
defaults to the first one that is, and that is sent. A choice field with one choice left is shown
as that value, not as a choice. A value a choice replaced (`formerly`), which an earlier run, a
saved autofill or an API request may still hold, is read as that choice.
"""

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.forms.boundfield import BoundField

from registry.model import BRANCH_PATTERN, Field, Strategy

FIELD_PREFIX = "f_"
TEXT_ROWS = 6
TEXT_ROWS_MAX = 24
TEXT_LINE_CHARS = 90  # about one line of a text field at desktop width
BRANCH_MAX = 100
# The same pattern as BRANCH_PATTERN for the browser, which reads it in its stricter "v" mode:
# "/" and "-" in a character class are escaped
BRANCH_HTML_PATTERN = r"(?!.*\.\.)[\w.][\w.\/\-]{0,99}"

_BLANK = (None, "")


def input_name(field: Field) -> str:
    """The name of the form control for a field. Prefixed, so no field can collide with the
    page's own controls (project, strategy, csrf token)."""
    return FIELD_PREFIX + field.input


def _check_branch(value: str) -> None:
    """The whole value must match the registry's pattern (a search would let anything through
    that merely contains a branch name)."""
    if not BRANCH_PATTERN.fullmatch(value):
        raise ValidationError(
            "A branch name uses letters, digits and . _ / - only, and does not start with - "
            "or contain ..",
            code="branch",
        )


class _Text(forms.CharField):
    """Text with its line breaks as plain newlines, so a limit counts what the person sees."""

    def to_python(self, value):
        value = super().to_python(value)
        return value.replace("\r\n", "\n").replace("\r", "\n") if value else value


class _Choice(forms.ChoiceField):
    """A choice that reads the values its choices replaced as those choices, and shows its default
    as chosen when nothing was sent for it (a run from before the field was added)."""

    def __init__(self, *, formerly: Mapping[str, str], **kwargs) -> None:
        super().__init__(**kwargs)
        self.formerly = formerly

    def prepare_value(self, value):
        return self.initial if value in _BLANK else self.formerly.get(str(value), value)

    def to_python(self, value):
        value = super().to_python(value)
        return self.formerly.get(value, value)


def _same(value: Any, wanted: Any) -> bool:
    """Whether a field's value is one of the values a `show_if` waits for."""
    if value is None:
        return False
    if isinstance(wanted, bool) or isinstance(value, bool):
        return isinstance(wanted, bool) and isinstance(value, bool) and value == wanted
    if isinstance(wanted, int | float):
        try:
            return float(value) == float(wanted)
        except (TypeError, ValueError):
            return False
    return str(value) == str(wanted)


def visible_inputs(fields: Sequence[Field], effective: Callable[[Field], Any]) -> dict[str, bool]:
    """Which fields are shown, given each field's value (`effective`: its own, or its default).

    A field depending on one that is itself hidden, one left out for this repository, or one that
    depends on it in a circle, is hidden."""
    by_input = {f.input: f for f in fields}
    memo: dict[str, bool] = {}

    def shown(name: str, path: tuple[str, ...] = ()) -> bool:
        if name in memo:
            return memo[name]
        if name in path:
            return False
        result = True
        for target, wanted in by_input[name].show_if.items():
            if (
                target not in by_input
                or not shown(target, (*path, name))
                or not any(_same(effective(by_input[target]), w) for w in wanted)
            ):
                result = False
                break
        memo[name] = result
        return result

    return {name: shown(name) for name in by_input}


@dataclass(frozen=True)
class Row:
    """One field of the form as the template draws it."""

    field: Field
    bound: BoundField
    show_if: str  # JSON for data-show-if, "" when always shown
    errors: tuple[str, ...]
    reason: str = ""  # why an autofill chose its value, shown under the field

    @property
    def kind(self) -> str:
        return self.field.type

    @property
    def dom_id(self) -> str:
        return f"{self.bound.auto_id}-row"

    @property
    def hint_id(self) -> str:
        return f"{self.bound.auto_id}-hint"

    @property
    def reason_id(self) -> str:
        return f"{self.bound.auto_id}-why"

    @property
    def described_by(self) -> str:
        """The ids of the help and the reason under the field, for aria-describedby."""
        ids = [self.hint_id] if self.field.help else []
        return " ".join([*ids, self.reason_id] if self.reason else ids)

    @property
    def fixed(self) -> tuple[str, str] | None:
        """(value, label) of a choice field with only one choice for this repository: shown as
        that value, not as a choice."""
        if self.kind != "choice":
            return None
        choices = list(self.bound.field.choices)
        return (str(choices[0][0]), str(choices[0][1])) if len(choices) == 1 else None


def text_rows(text: str) -> int:
    """Rows for a text field holding `text`: enough to show it all, from TEXT_ROWS to
    TEXT_ROWS_MAX."""
    lines = sum(max(1, math.ceil(len(line) / TEXT_LINE_CHARS)) for line in str(text).splitlines())
    return max(TEXT_ROWS, min(lines + 1, TEXT_ROWS_MAX))


class StrategyForm(forms.Form):
    """The form of `strategy` for a repository in `role`. Bind it to POST data to validate."""

    def __init__(
        self,
        strategy: Strategy,
        repo: str,
        role: str,
        *args,
        show_errors: bool = True,
        **kwargs,
    ) -> None:
        kwargs.setdefault("auto_id", f"id_{strategy.project_key}_{strategy.key}_%s")
        super().__init__(*args, **kwargs)
        self.strategy = strategy
        self.repo, self.role = repo, role
        self.show_errors = show_errors
        self.declared = tuple(f for f in strategy.fields if f.applies_to(repo, role))
        self.by_input = {f.input: f for f in self.declared}
        for declared in self.declared:
            self.fields[input_name(declared)] = self._build(declared, repo, role)
            if self.is_bound and declared.type == "text":
                # a filled-in form (autofill, a rerun, a redraw) shows its text without scrolling
                name = input_name(declared)
                self.fields[name].widget.attrs["rows"] = text_rows(self.data.get(name) or "")
        self.visible: dict[str, bool] = {}

    # ---------------------------------------------------------------- building

    @staticmethod
    def _build(field: Field, repo: str, role: str) -> forms.Field:
        common: dict[str, Any] = {"required": False, "label": field.label}
        match field.type:
            case "text":
                built: forms.Field = _Text(
                    max_length=field.max_length,
                    widget=forms.Textarea(attrs={"rows": TEXT_ROWS}),
                    initial=field.default,
                    **common,
                )
            case "choice":
                offered = field.visible_choices(repo, role)
                built = _Choice(
                    choices=[(c.value, c.label) for c in offered],
                    formerly={old: c.value for c in offered for old in c.formerly},
                    widget=forms.RadioSelect,
                    initial=field.default_for(repo, role),
                    **common,
                )
            case "bool":
                built = forms.BooleanField(initial=bool(field.default), **common)
            case "number":
                low = None if field.min is None else math.ceil(field.min)
                high = None if field.max is None else math.floor(field.max)
                default = None if field.default is None else int(field.default)
                built = forms.IntegerField(
                    min_value=low,
                    max_value=high,
                    widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
                    initial=default,
                    **common,
                )
            case _:  # branch
                built = forms.CharField(
                    max_length=BRANCH_MAX,
                    validators=[_check_branch],
                    widget=forms.TextInput(
                        attrs={
                            "pattern": BRANCH_HTML_PATTERN,
                            "autocapitalize": "off",
                            "spellcheck": "false",
                        }
                    ),
                    initial=field.default,
                    **common,
                )
        return built

    # ---------------------------------------------------------------- values

    def _effective(self, field: Field, value: Any) -> Any:
        """A field's value, or its default (for this repository) when it was left blank."""
        if field.type == "bool":
            return bool(value) if value is not None else bool(field.default)
        return field.default_for(self.repo, self.role) if value in _BLANK else value

    def _raw(self, field: Field) -> Any:
        return self[input_name(field)].value()

    def clean(self):
        cleaned = super().clean()
        key_of = {f.input: input_name(f) for f in self.declared}

        def effective(field: Field) -> Any:
            key = key_of[field.input]
            return self._effective(field, cleaned.get(key, self._raw(field)))

        self.visible = visible_inputs(self.declared, effective)
        for declared in self.declared:
            key = key_of[declared.input]
            if not self.visible[declared.input]:
                # a hidden field's value is dropped, and so is any complaint about it
                cleaned.pop(key, None)
                self.errors.pop(key, None)
            elif (
                declared.required
                and key not in self.errors
                and self._effective(declared, cleaned.get(key)) in _BLANK
            ):
                self.add_error(key, "This field is required.")
        return cleaned

    def _provided(self, field: Field) -> Any:
        return self.cleaned_data.get(input_name(field))

    def values(self) -> dict[str, Any]:
        """Each shown field's value, its default where the person left it: the form as it
        stands. Typed (bool, int); a field with neither value nor default is left out."""
        found: dict[str, Any] = {}
        for declared in self.declared:
            if not self.visible.get(declared.input):
                continue
            value = self._effective(declared, self._provided(declared))
            if value in _BLANK:
                continue
            found[declared.input] = int(value) if declared.type == "number" else value
        return found

    def inputs(self) -> dict[str, str]:
        """What the form adds to the run's inputs, as strings. A value equal to the field's
        default is not sent, and neither is a blank text or branch."""
        sent: dict[str, str] = {}
        for declared in self.declared:
            if not self.visible.get(declared.input):
                continue
            value = self._provided(declared)
            if declared.type == "choice":
                # this repository's default may not be the declared one the backend assumes
                value = self._effective(declared, value)
            if declared.type != "bool" and value in _BLANK:
                continue
            if declared.default is not None and self._effective(declared, value) == (
                bool(declared.default) if declared.type == "bool" else declared.default
            ):
                continue
            if declared.type == "bool":
                sent[declared.input] = "true" if value else "false"
            else:
                sent[declared.input] = str(int(value) if declared.type == "number" else value)
        return sent

    def instructions(self) -> str:
        """The first text field with something in it, for the run page to show word for word."""
        for declared in self.declared:
            if declared.type == "text" and self.visible.get(declared.input):
                value = self._effective(declared, self._provided(declared))
                if value not in _BLANK:
                    return str(value)
        return ""

    def options(self) -> list[dict[str, str]]:
        """Every shown field with a value, in field order, as {label, value_label}: how the
        confirm and run pages say what was asked. The instructions are shown separately."""
        said = self.instructions()
        shown_instructions = False
        found = []
        for declared in self.declared:
            if not self.visible.get(declared.input):
                continue
            value = self._effective(declared, self._provided(declared))
            if value in _BLANK:
                continue
            if declared.type == "text" and said and not shown_instructions and value == said:
                shown_instructions = True
                continue
            if declared.type == "choice":
                names = {c.value: c.label for c in declared.choices}
                text = names.get(str(value), str(value))
            elif declared.type == "bool":
                text = "Yes" if value else "No"
            else:
                text = str(int(value) if declared.type == "number" else value)
            found.append({"label": declared.label, "value_label": text})
        return found

    def carried(self) -> list[tuple[str, str]]:
        """The values the person gave, as (control name, value) pairs for hidden inputs, so the
        confirm page can send them back (to start, or to return to the form with them)."""
        pairs = []
        for declared in self.declared:
            if not self.visible.get(declared.input):
                continue
            value = self._provided(declared)
            if declared.type == "bool":
                if value:
                    pairs.append((input_name(declared), "true"))
            elif value not in _BLANK:
                pairs.append((input_name(declared), str(value)))
        return pairs

    # ---------------------------------------------------------------- drawing

    @property
    def rows(self) -> list[Row]:
        """The fields for the template. Every one is drawn: the page hides those whose `show_if`
        is not met (and without JavaScript shows them all), and the server drops their values."""
        found = []
        for declared in self.declared:
            bound = self[input_name(declared)]
            wanted = {target: list(values) for target, values in declared.show_if.items()}
            errors = tuple(bound.errors) if self.is_bound and self.show_errors else ()
            found.append(
                Row(
                    field=declared,
                    bound=bound,
                    show_if=json.dumps(wanted, separators=(",", ":")) if wanted else "",
                    errors=errors,
                )
            )
        return found

    def __bool__(self) -> bool:  # an empty form (no fields) is still a form
        return True


def as_sent(values: Mapping[str, Any]) -> dict[str, str]:
    """Typed values by input (StrategyForm.values(), a run's field_values, an autofill's values)
    as the form's own controls send them, to draw the form again with them."""
    sent = {}
    for name, value in (values or {}).items():
        sent[FIELD_PREFIX + str(name)] = (
            ("true" if value else "false") if isinstance(value, bool) else str(value)
        )
    return sent


def bind(
    strategy: Strategy, repo: str, role: str, data: Mapping[str, Any] | None, **kwargs
) -> StrategyForm:
    """The form for `strategy`, bound to `data` when there is any."""
    return StrategyForm(strategy, repo, role, data=data, **kwargs)
