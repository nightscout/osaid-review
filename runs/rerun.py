"""Testing again with the options of an earlier run: the pull request page's form, with the
same strategy chosen and the same values filled in. It is only a form: nothing starts until the
person goes through the confirm step, and the start checks everything again from the registry."""

from runs.forms import FIELD_PREFIX
from runs.pageforms import Bound

from .models import TestRun
from .templatetags.run_tags import strategy_exists

RETIRED = (
    "This strategy has been retired. The result is kept; it cannot be run again. "
    "Choose a current strategy on the pull request."
)


def _data(run: TestRun) -> dict[str, str]:
    """The run's form values as the form's own controls send them."""
    sent = {}
    for name, value in (run.field_values or {}).items():
        sent[FIELD_PREFIX + str(name)] = (
            ("true" if value else "false") if isinstance(value, bool) else str(value)
        )
    return sent


def fill(pr, run_id: int, selected: str) -> tuple[str, Bound | None, str]:
    """(strategy to select, the form's values, a note for the page) for `?rerun=<run id>`.

    Only a run of this very pull request counts. A strategy that is no longer in the registry is
    not selected and nothing is filled in: the note says why."""
    run = TestRun.objects.filter(pk=run_id, pull_id=pr.pk).first()
    if run is None:
        return selected, None, ""
    if not strategy_exists(run.project_key, run.strategy_key):
        return selected, None, RETIRED
    value = f"{run.project_key}/{run.strategy_key}"
    note = f"Options filled in from run #{run.pk}. Review them, then start the test again."
    return value, Bound(value, _data(run), show_errors=False), note
