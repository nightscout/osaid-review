"""The form as the agent fills it: a JSON schema of the strategy's fields, and the agent's answer
checked by the form itself.

The schema covers every field the form shows for this repository and role (StrategyForm.declared:
a field limited to other repositories or roles is left out), each typed as its control takes it:

    choice  a string, one of the values offered for this repository and role
    text    a string, at most the field's length
    bool    true or false
    number  an integer between the field's minimum and maximum
    branch  a string the form's branch pattern accepts, or "" for none

The answer is {"inputs": {input: value}, "reasons": {input: one sentence}}, every input in both.
The form is the authority, not the model: each value is bound to the real StrategyForm, and one
it rejects is dropped back to its field's default, with a reason that says so.
"""

import math
from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ValidationError

from registry.model import Field, Strategy
from runs.forms import BRANCH_MAX, FIELD_PREFIX, StrategyForm, input_name

REASON_MAX = 300
# The form's branch pattern (registry.model.BRANCH_PATTERN) for JSON Schema, which also takes ""
BRANCH_SCHEMA_PATTERN = r"^(?:(?!.*\.\.)[\w.][\w./-]{0,99})?$"

_MISSING = object()


def form_for(strategy: Strategy, form_repo: str, role: str, data=None) -> StrategyForm:
    return StrategyForm(strategy, form_repo, role, data=data)


def _value_schema(field: Field, form: StrategyForm) -> dict[str, Any]:
    described = {
        "description": f"{field.label}. {field.help}".strip() if field.help else field.label
    }
    match field.type:
        case "choice":
            offered = [str(value) for value, _ in form.fields[input_name(field)].choices]
            return {"type": "string", "enum": offered, **described}
        case "text":
            limit = {"maxLength": field.max_length} if field.max_length else {}
            return {"type": "string", **limit, **described}
        case "bool":
            return {"type": "boolean", **described}
        case "number":
            bounds: dict[str, int] = {}
            if field.min is not None:
                bounds["minimum"] = math.ceil(field.min)
            if field.max is not None:
                bounds["maximum"] = math.floor(field.max)
            return {"type": "integer", **bounds, **described}
        case _:  # branch
            return {
                "type": "string",
                "maxLength": BRANCH_MAX,
                "pattern": BRANCH_SCHEMA_PATTERN,
                **described,
            }


def schema(form: StrategyForm) -> dict[str, Any]:
    """The JSON schema of the answer, for this form (its repository and role)."""
    names = [field.input for field in form.declared]
    return {
        "type": "object",
        "properties": {
            "inputs": {
                "type": "object",
                "properties": {f.input: _value_schema(f, form) for f in form.declared},
                "required": names,
                "additionalProperties": False,
            },
            "reasons": {
                "type": "object",
                "properties": {name: {"type": "string", "maxLength": REASON_MAX} for name in names},
                "required": names,
                "additionalProperties": False,
            },
        },
        "required": ["inputs", "reasons"],
        "additionalProperties": False,
    }


def _sent(field: Field, value: Any) -> str | None:
    """The value as the field's control sends it, or None for one of the wrong kind."""
    if field.type == "bool":
        return ("true" if value else "") if isinstance(value, bool) else None
    if field.type == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return str(int(value)) if float(value).is_integer() else None
    return value if isinstance(value, str) else None


def _sentence(value: Any) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    return text if len(text) <= REASON_MAX else text[: REASON_MAX - 1].rstrip() + "…"


def _dropped(why: str) -> str:
    return f"Dropped ({why.rstrip('.')}): the default is filled in instead."


def check(
    strategy: Strategy, form_repo: str, role: str, answer: Any
) -> tuple[dict[str, Any], dict[str, str]]:
    """(values, reasons) from the agent's answer, after the form has had its say.

    `values` holds every input with a value, typed as StrategyForm.values() types them: the one
    the form accepted, else its field's default for this repository (a field with neither is
    left out, so the form shows it blank). `reasons` holds a sentence for every field: the
    agent's, or why its value was dropped."""
    inputs = answer.get("inputs") if isinstance(answer, Mapping) else None
    given_reasons = answer.get("reasons") if isinstance(answer, Mapping) else None
    inputs = inputs if isinstance(inputs, Mapping) else {}
    given_reasons = given_reasons if isinstance(given_reasons, Mapping) else {}
    form = form_for(strategy, form_repo, role)
    data: dict[str, str] = {}
    cleaned: dict[str, Any] = {}
    reasons: dict[str, str] = {}
    for field in form.declared:
        key = input_name(field)
        given = inputs.get(field.input, _MISSING)
        reasons[field.input] = _sentence(given_reasons.get(field.input))
        if given is _MISSING:
            reasons[field.input] = _dropped("no value given")
            continue
        sent = _sent(field, given)
        if sent is None:
            reasons[field.input] = _dropped(f"not a {field.type} value")
            continue
        try:
            cleaned[field.input] = form.fields[key].clean(sent)
        except ValidationError as error:
            reasons[field.input] = _dropped(" ".join(error.messages))
            continue
        if sent:
            data[key] = sent
    # Then the form as a whole: a field that depends on another, one that is required
    bound = form_for(strategy, form_repo, role, data)
    if not bound.is_valid():
        for key, messages in bound.errors.items():
            name = key.removeprefix(FIELD_PREFIX)
            if name in reasons:
                reasons[name] = _dropped(" ".join(messages))
                data.pop(key, None)
                cleaned.pop(name, None)
    values = {}
    for field in form.declared:
        value = cleaned.get(field.input)
        if value in (None, ""):
            value = _default(field, form)
        if value not in (None, ""):
            values[field.input] = value
    return values, reasons


def _default(field: Field, form: StrategyForm) -> Any:
    default = field.default_for(form.repo, form.role)
    if field.type == "bool":
        return bool(default)
    if default is None:
        return None
    return int(default) if field.type == "number" else default
