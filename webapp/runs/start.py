"""Starting a run: every check, then the row, the audit entry and the driver's `start`.

Nothing here trusts the confirm page or the picker. A request to start carries a project key, a
strategy key and form values, and `prepare` works out everything else from the registry and the
saved pull request, in this order, refusing at the first thing that is wrong:

    the pull request is open
    the strategy exists in that project, and applies to this pull request's repository
    the runner (the way to run it) exists and this server offers it
    for a runner that starts something: the person may start tests in the project (a rule on the
        project's own repository or team, never on the repository the pull request lives in;
        asked of GitHub there and then at the start itself, see `prepare`), and a private
        repository is one the runner's machines can read
    the values fit the form (values for undeclared inputs are never read)

Then `check_limits`, and `start_run`. The repository, workflow, ref and connection of the
backend come from the runner's snapshot, and the pull request's repository and number from its
saved row. A dispatch is never retried.

A runner that starts nothing (it hands out a command) needs no access to start tests, reads no
private repository and has no limits: the person runs the command on their own computer, with
their own access. `command_for` gives it.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.http import HttpRequest

from accounts import repo_access
from accounts.access import Decision, SignInAgain, decide_now, project_decisions
from adapters import get_adapter
from drivers import Started, get_driver
from github import GitHubUnavailable
from pulls.access import applicable, forks_off_reason, view_only_reason
from pulls.membership import Member, Resolution
from pulls.models import PullRequest
from registry import get_registry
from registry.model import Project, Runner, Strategy

from . import limits
from .execution import executes, executor_key, local_mode, offered, offers_outcome, valid_outcome
from .forms import StrategyForm
from .inputs import build_inputs
from .models import QUEUED, START_FAILED, AuditEvent, TestRun

logger = logging.getLogger(__name__)

DUPLICATE = "This pull request is already being tested this way, with these options."


class Refused(Exception):
    """A request that must not start a run, with the sentence the person reads."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 400,
        runs: tuple[TestRun, ...] = (),
        duplicate: TestRun | None = None,
        sign_in: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.runs = runs  # active runs to link to
        self.duplicate = duplicate
        self.sign_in = sign_in  # signing in with GitHub again would settle it


class InvalidValues(Exception):
    """The form values do not fit the strategy's form. `form` is bound and carries the errors."""

    def __init__(self, form: StrategyForm) -> None:
        super().__init__("invalid values")
        self.form = form


@dataclass
class Prepared:
    project: Project
    strategy: Strategy
    member: Member
    resolution: Resolution
    pr: PullRequest
    form: StrategyForm
    runner: Runner

    @property
    def entry_value(self) -> str:
        return f"{self.project.key}/{self.strategy.key}"

    @property
    def starts(self) -> bool:
        """Whether going on starts a run (and not only shows a command)."""
        return executes(self.runner)

    @property
    def values(self) -> dict[str, Any]:
        return self.form.values()


def prepare(
    request: HttpRequest, resolution: Resolution, pr: PullRequest, post: Any, *, live: bool = False
) -> Prepared:
    """Check a request to start against everything the server knows. Raises Refused, or
    InvalidValues for values that do not fit, or GitHubUnavailable when access cannot be read.

    `live` is the start itself: for a runner that starts something, the person's access to the
    project is then asked of GitHub now rather than taken from the session (the confirm page
    only restates, so the session's copy does for it), and if GitHub cannot say, the start is
    refused."""
    if not pr.is_open:
        raise Refused("This pull request is closed. No new tests can be started.")
    registry = get_registry()
    try:
        project = registry.project(post.get("project", ""))
        strategy = project.strategy(post.get("strategy", ""))
    except KeyError:
        raise Refused("That test strategy does not exist.") from None
    if repo_access.current().strategy_hidden(project.key, strategy.key):
        raise Refused("That test strategy does not exist.")
    member = resolution.member(project.key)
    if member is not None and member.forks_off:
        raise Refused(forks_off_reason(project), status=403)
    if member is None or strategy not in applicable(project, member):
        raise Refused(f"The {strategy.label} does not apply to this pull request.")
    decision = project_decisions(request).get(project.key)
    allowed = decision is not None and decision.allowed
    runner = _runner(strategy, post.get("runner", ""), allowed, resolution)
    if executes(runner):
        if live:
            decision = _decided_now(request, project)
            allowed = decision is not None and decision.allowed
        if not allowed:
            login = request.user.get_username()
            raise Refused(
                f"You cannot start {project.name} tests. "
                + view_only_reason(decision, member, resolution.repo, login),
                status=403,
            )
        if resolution.private and not runner.reads_private(resolution.repo):
            raise Refused(
                f"The {strategy.label} on {runner.label} cannot read this private repository, "
                "so it cannot test it.",
                status=403,
            )
    form = StrategyForm(strategy, member.counts_as, member.role, data=post)
    if not form.is_valid():
        raise InvalidValues(form)
    return Prepared(project, strategy, member, resolution, pr, form, runner)


def access_unconfirmed(project: Project) -> str:
    """Why a start was refused when GitHub could not be asked about the person's access."""
    return (
        f"You cannot start {project.name} tests. GitHub could not confirm your access just now, "
        "so nothing was started. Try again in a moment."
    )


def sign_in_first(project: Project) -> str:
    """Why a start was refused when only a new sign-in can confirm the person's access."""
    return (
        f"Sign in with GitHub again to start {project.name} tests: your last sign-in is too old "
        "to check your access with. Nothing was started."
    )


def _decided_now(request: HttpRequest, project: Project) -> Decision | None:
    """The person's access to the project, from GitHub now. Refused (and nothing started) when
    GitHub cannot be reached, or would only answer the person's own token and theirs has expired:
    an answer that cannot be checked is a no."""
    try:
        return decide_now(request, project.key)
    except GitHubUnavailable:
        raise Refused(access_unconfirmed(project), status=403) from None
    except SignInAgain:
        raise Refused(sign_in_first(project), status=403, sign_in=True) from None


def usable(runner: Runner, allowed: bool, resolution: Resolution) -> bool:
    """Whether a person whose access decision is `allowed` can use the runner on this pull
    request: offered here, and for one that starts something, access and a readable repository."""
    if not offered(runner):
        return False
    if not executes(runner):
        return True
    return allowed and (not resolution.private or runner.reads_private(resolution.repo))


def _runner(strategy: Strategy, key: str, allowed: bool, resolution: Resolution) -> Runner:
    """The runner asked for. With none named (the page always names one), a request to start: the
    first runner that starts something and this person can use, else the first that starts
    something (which the checks after this refuse, with the reason), else the first offered."""
    if key:
        try:
            runner = strategy.runner(key)
        except KeyError:
            raise Refused("That way of running the test does not exist.") from None
        if not offered(runner):
            raise Refused(f"{runner.label} is not available on this server.")
        return runner
    candidates = [r for r in strategy.runners if offered(r)]
    if not candidates:
        raise Refused(f"The {strategy.label} cannot be run on this server.")
    starting = [r for r in candidates if executes(r)]
    found = next((r for r in starting if usable(r, allowed, resolution)), None)
    return found or (starting or candidates)[0]


def check_limits(user: Any, prepared: Prepared) -> None:
    """Refuse a start that repeats an active run, that would run on this computer while another
    test does, or that goes over the person's starts in the window (runs/limits.py). A runner that
    starts nothing has no limits."""
    if not prepared.starts:
        return
    strategy, runner = prepared.strategy, prepared.runner
    duplicate = limits.duplicate_of(
        prepared.pr.pk, prepared.project.key, strategy.key, runner.key, prepared.values
    )
    if duplicate is not None:
        raise Refused(DUPLICATE, status=409, duplicate=duplicate)
    state = limits.status(user, strategy, runner)
    if state.busy:
        raise Refused(state.busy_message, status=429, runs=state.active)
    if state.used_up:
        raise Refused(state.used_up_message, status=429)


def snapshot(project: Project, strategy: Strategy, runner: Runner) -> dict[str, Any]:
    """The strategy and the runner as a run keeps them: what its page shows, and what its driver
    needs. The driver is the runner's own, whichever one executes the run."""
    driver = get_driver(runner.driver)
    config = {k: runner.options[k] for k in driver.config_keys if k in runner.options}
    return json.loads(
        json.dumps(
            {
                "project_name": project.name,
                "label": strategy.label,
                "summary": strategy.summary,
                "runner_key": runner.key,
                "runner_label": runner.label,
                "runs_on": runner.runs_on,
                "typical_minutes": list(runner.typical_minutes or (0, 0)),
                "driver": runner.driver,
                "result": strategy.result,
                "capabilities": sorted(driver.capabilities),
                "provides": sorted(get_adapter(strategy.result).provides),
                "driver_config": config,
                # what a field left at its default means (such a value is not sent): a driver
                # that chooses by an input's value reads it from here
                "input_defaults": {
                    f.input: str(f.default).lower()
                    if isinstance(f.default, bool)
                    else str(f.default)
                    for f in strategy.fields
                    if f.default is not None
                },
                "connection": runner.connection,
                "max_per_user": runner.max_per_user,
                "limit_hours": runner.limit_hours,
            }
        )
    )


def command_for(prepared: Prepared) -> str:
    """The command a runner that starts nothing hands out, for these values."""
    inputs = build_inputs(
        prepared.strategy, prepared.member.role, prepared.pr, 0, prepared.form.inputs()
    )
    return get_driver(prepared.runner.driver).script(prepared.runner, inputs)


def audit(
    action: str,
    login: str,
    *,
    project_key: str = "",
    strategy_key: str = "",
    pr: PullRequest | None = None,
    run: TestRun | None = None,
    inputs: dict | None = None,
    detail: str = "",
    repo: str = "",
    number: int | None = None,
    via_token=None,
) -> AuditEvent:
    """Record it, linked to the saved pull request `pr` when there is one. `repo` and `number`
    name the pull request when there is no saved one; `via_token` is the API token it came
    with, if any."""
    return AuditEvent.objects.create(
        via_token=via_token,
        action=action,
        login=login,
        project_key=project_key,
        strategy_key=strategy_key,
        run=run,
        pull=pr,
        repo=pr.repo if pr else repo,
        number=pr.number if pr else number,
        inputs=inputs or {},
        detail=detail,
    )


def _fail(run: TestRun, reason: str) -> None:
    run.state = START_FAILED
    run.failure_reason = reason
    run.save()


def start_run(user: Any, prepared: Prepared, outcome: str = "", via_token=None) -> TestRun:
    """Create the run, record who asked, and hand it to the driver that executes it.

    The row exists before the driver is called (its inputs may name the run's id). A driver that
    refuses, or raises, leaves the run as "could not start" with the reason: nothing is retried.
    `outcome` is how a stand-in run should end; it is kept only when a stand-in executes it
    (offline), and ignored wherever the runner's own driver does. `via_token` is the API token
    the request came with, kept on the run and its audit entry."""
    strategy, runner, pr = prepared.strategy, prepared.runner, prepared.pr
    login = user.get_username()
    executor = executor_key(runner.driver)
    state: dict[str, Any] = {}
    if offers_outcome() and valid_outcome(outcome):
        state["outcome"] = outcome
    with transaction.atomic():
        run = TestRun.objects.create(
            requested_by=user,
            requested_login=login,
            project_key=prepared.project.key,
            strategy_key=strategy.key,
            runner_key=runner.key,
            strategy_snapshot=snapshot(prepared.project, strategy, runner),
            pull=pr,
            repo=pr.repo,
            number=pr.number,
            title=pr.title,
            head_sha_at_request=pr.head_sha,
            head_repo=pr.head_repo,
            is_fork=pr.is_fork,
            author_login=pr.author_login,
            author_association=pr.author_association,
            role=prepared.member.role,
            options=prepared.form.options(),
            field_values=prepared.values,
            instructions=prepared.form.instructions(),
            local_mode=local_mode(),
            driver_used=executor,
            driver_state=state,
            via_token=via_token,
        )
        try:
            run.inputs = build_inputs(
                strategy, prepared.member.role, pr, run.pk, prepared.form.inputs()
            )
        except Exception:
            logger.exception("Could not build the inputs of run %s", run.pk)
            run.state = START_FAILED
            run.failure_reason = "The request could not be put together. Nothing ran."
        run.save()
        audit(
            AuditEvent.START,
            login,
            project_key=run.project_key,
            strategy_key=run.strategy_key,
            pr=pr,
            run=run,
            inputs=run.inputs,
            via_token=via_token,
        )
    if run.state == START_FAILED:
        return run

    try:
        started: Started = get_driver(executor).start(run, run.inputs)
    except Exception:
        # the driver's message may hold anything: log it, show the person a plain sentence
        logger.exception("The driver could not start run %s", run.pk)
        _fail(run, "The request could not be sent. Nothing ran.")
        return run
    if started.ok:
        run.external_id = started.external_id or ""
        run.external_url = started.url or ""
        run.state = QUEUED
        run.save()
    else:
        _fail(run, started.failure or "The request was refused. Nothing ran.")
    return run
