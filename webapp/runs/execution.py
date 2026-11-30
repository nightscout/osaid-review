"""Which driver executes a run, and the few things that follow from the answer.

This is the one place in `runs/` that names the local stand-in driver; tests/test_runs_acceptance.py
lists it as the only file allowed to. Nothing else in the app branches on a driver's key.

The stand-in executes runs in offline local mode, and nowhere else. There the pull requests are
invented, so it executes every run, whatever driver the runner names (one on this computer too),
and the confirm page asks how the run should end. Wherever the GitHub data is real (live-read
and real sign-in local modes, and deployed) the runner's own driver executes every run: a
start is a real run, nothing is faked on a real pull request, and the confirm page never offers
an outcome. The run's snapshot always records the runner's own driver, so a stand-in run's page
looks like the real thing, and `driver_used` records the one that executed it.

A runner whose driver runs on this machine (`runs_here`: a process on the computer the app runs
on) is offered only when settings.LOCAL_RUNS is on. A runner whose driver runs nothing (it hands
out a command) is always offered and never executed.
"""

from django.conf import settings
from django.core.management.base import CommandError

from drivers import driver_keys, get_driver
from github import GitHubError, get_gateway
from osaid_review.localmode import LIVE_READ, OFFLINE, REAL_SIGN_IN

STAND_IN_KEY = "fake"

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
    LIVE_READ: "real GitHub data",
    REAL_SIGN_IN: "real GitHub sign-in",
    # recorded on runs started before live-runs became part of live-read
    "live-runs": "live runs",
}


def stand_in_executes() -> bool:
    """Whether the local stand-in driver, and not the runner's own, executes runs now: only in
    offline local mode, whose pull requests are invented. Never where the data is real."""
    return settings.LOCAL_MODE == OFFLINE


def executor_key(runner_driver: str) -> str:
    """The key of the driver that will execute a run of a runner that names `runner_driver`."""
    return STAND_IN_KEY if stand_in_executes() else runner_driver


def offered(runner) -> bool:
    """Whether this server offers the runner at all: one that runs on this machine only when
    settings.LOCAL_RUNS is on."""
    driver = get_driver(runner.driver)
    return not getattr(driver, "runs_here", False) or bool(settings.LOCAL_RUNS)


def executes(runner) -> bool:
    """Whether choosing the runner starts a run (and not only shows a command)."""
    return bool(getattr(get_driver(runner.driver), "executes", True))


def driver_for(run):
    """The driver that executes (and follows, and cancels) `run`."""
    return get_driver(run.driver_used)


def local_mode() -> str:
    """The local mode the app is in, "" when deployed."""
    return settings.LOCAL_MODE or ""


def offers_outcome() -> bool:
    """Whether the confirm page asks how the run should end: only where the stand-in executes
    it (offline). Never over real data, and never deployed."""
    return stand_in_executes()


def valid_outcome(value: str) -> bool:
    return value in {key for key, _ in OUTCOME_CHOICES}


def runs_for_real() -> bool:
    """Whether a confirmed start from a laptop is real: a run on real machines (another
    machine's, or for a runner that runs here, this laptop's own). Every local mode with real
    GitHub data (live-read, real sign-in); not offline, where the stand-in runs it. False when
    deployed, where every start is real and the confirm page says nothing about it."""
    return bool(settings.LOCAL_MODE) and not stand_in_executes()


def runs_here(runner_driver: str) -> bool:
    return bool(getattr(get_driver(runner_driver), "runs_here", False))


def here_driver_keys() -> list[str]:
    """The keys of the drivers whose runs execute on this machine."""
    return [key for key in driver_keys() if runs_here(key)]


def token_account() -> str | None:
    """The GitHub account the personal token of live-read mode belongs to (the account its runs
    are started as), if it can be told. Real sign-in starts runs through the connection's App,
    or when it has none, through the personal token, whose owner it does not look up."""
    if settings.LOCAL_MODE != LIVE_READ:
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
