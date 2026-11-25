"""Which driver executes a run, and the few things that follow from the answer.

This is the one place in `runs/` that names the local stand-in driver; tests/test_runs_flow.py
lists it as the only file allowed to. Nothing else in the app branches on a driver's key.

In local mode with no real runs (offline, live-read, and real sign-in without LOCAL_REAL_RUNS)
the stand-in executes every run, whatever driver the strategy names. In live-runs, in real
sign-in with LOCAL_REAL_RUNS, and when deployed, the strategy's own driver does. The run's
snapshot always records the strategy's own driver, so the run page looks like the real thing,
and `driver_used` records the one that executed it.
"""

from django.conf import settings
from django.core.management.base import CommandError

from drivers import get_driver
from github import GitHubError, get_gateway
from osaid_review.localmode import LIVE_READ, LIVE_RUNS, OFFLINE, REAL_SIGN_IN

STAND_IN_KEY = "fake"
STAND_IN_MODES = (OFFLINE, LIVE_READ)

OUTCOME_LABEL = "Outcome of this fake run"
OUTCOME_CHOICES = (
    ("works", "Works"),
    ("broken", "Broken"),
    ("inconclusive", "Inconclusive"),
    ("no-verdict", "No verdict"),
    ("failed", "Failed"),
    ("could-not-start", "Could not start"),
)
# What the run page says about a run started in local mode
LOCAL_MODE_NOTES = {
    OFFLINE: "offline fixtures",
    LIVE_READ: "live read",
    LIVE_RUNS: "live runs",
    REAL_SIGN_IN: "real GitHub sign-in",
}


def stand_in_executes() -> bool:
    """Whether the local stand-in driver, and not the strategy's own, executes runs now."""
    mode = settings.LOCAL_MODE
    if mode == REAL_SIGN_IN:
        return not settings.LOCAL_REAL_RUNS
    return mode in STAND_IN_MODES


def executor_key(strategy_driver: str) -> str:
    """The key of the driver that will execute a run of a strategy that names `strategy_driver`."""
    return STAND_IN_KEY if stand_in_executes() else strategy_driver


def driver_for(run):
    """The driver that executes (and follows, and cancels) `run`."""
    return get_driver(run.driver_used)


def local_mode() -> str:
    """The local mode the app is in, "" when deployed."""
    return settings.LOCAL_MODE or ""


def offers_outcome(strategy_driver: str) -> bool:
    """Whether the confirm page asks how the run should end: local mode, stand-in executing."""
    return bool(settings.LOCAL_MODE) and executor_key(strategy_driver) == STAND_IN_KEY


def valid_outcome(value: str) -> bool:
    return value in {key for key, _ in OUTCOME_CHOICES}


def runs_for_real() -> bool:
    """Whether a confirmed start sends a real run to real machines from a laptop."""
    return settings.LOCAL_MODE == LIVE_RUNS or (
        settings.LOCAL_MODE == REAL_SIGN_IN and bool(settings.LOCAL_REAL_RUNS)
    )


def token_account() -> str | None:
    """The GitHub account the personal token of live-runs mode belongs to, if it can be told.
    Real sign-in starts runs through the connection's App, or when it has none, through the
    personal token, whose owner it does not look up."""
    if settings.LOCAL_MODE != LIVE_RUNS:
        return None
    lookup = getattr(get_gateway(), "token_login", None)
    if lookup is None:
        return None
    try:
        return lookup() or None
    except GitHubError:
        return None


def advance(run) -> None:
    """Move a stand-in run on by one step (the `advance_run` command). Raises CommandError for
    a run that something else executes."""
    from .sync import sync_run

    if run.driver_used != STAND_IN_KEY:
        raise CommandError(f"Run {run.pk} is not executed by the local stand-in driver.")
    if not run.is_active:
        raise CommandError(f"Run {run.pk} is not active: it is {run.state_label.lower()}.")
    run.driver_state["advance"] = int(run.driver_state.get("advance", 0)) + 1
    sync_run(run)
