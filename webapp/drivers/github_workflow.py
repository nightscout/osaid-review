"""Dispatches a `workflow_dispatch` GitHub Actions workflow, follows its run, cancels it and
exposes its artifacts. Covers any strategy whose runner is a workflow, whoever hosts it.

The driver reads only what the run carries: `run.strategy_snapshot` (the `driver_config`, the
`connection` name, the `result` key), `run.driver_state`, `run.pk`, `run.created_at`. It never
reads the live registry, and its HTTP is `github.live.GitHubClient`'s (api.github.com only,
timeouts of 5 s and 15 s, paths and statuses in logs, never a token, header or body).

What GitHub answers to a dispatch (REST docs, "Create a workflow dispatch event", read
2026-11-25; changelog 2026-02-19 "Workflow dispatch API now returns run IDs"): with
`"return_run_details": true` in the body, a 200 with `workflow_run_id`, `run_url` (the API
address) and `html_url`; without it, 204 and no body. Some secondary sources call the id
`run_id`, and the changelog only says "workflow ID", so `workflow_run_id`, `run_id`, then the
id inside `run_url` or `html_url`, then `id` are accepted, in that order. The docs state no
special API version for it; the client's `2022-11-28` is sent.

Limits worth knowing:

- A dispatch is never retried. If the request fails in a way that leaves it unknown whether
  GitHub got it (a timeout), the start is reported as failed and the person must look at the
  repository's Actions tab before trying again.
- When GitHub answers 204, the run is found by listing `workflow_dispatch` runs created at or
  after the dispatch (less a few seconds of clock skew) and matching its name against
  `match_run_name` (one template, or a list of them for a workflow whose run name differs with
  its inputs), rendered with `{inputs.<name>}` from the inputs sent. This driver cannot
  know which runs another osaid-review run already claimed, so two runs dispatched within
  seconds of each other with identical inputs can be mixed up (the run limits make that rare).
  `{pr.*}` placeholders render empty: put anything needed to tell runs apart in the inputs.
  Without `match_run_name` a run is adopted only if it is the only candidate.

Which workflow, and which inputs. A runner names one `workflow`, or a `workflow_input` and a
`workflows` table: the value of that input picks the file (a test runner with a workflow per
device, say). GitHub refuses an input a workflow does not declare, so when `inputs` is given (on the
runner, for every workflow, and on each workflow for its own) only those are sent; without it,
every input is. `rename` sends an input under the workflow's own name for it. The file chosen is
kept in `driver_state["workflow"]`, so following the run never depends on the config again.

The job whose steps are progress is matched by name: exactly, or as the called job of a reusable
workflow, which GitHub names "<caller job> / <job>".

Run states and conclusions are mapped as in `_STATE` and `_CONCLUSION`.
"""

import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from github.connections import connection_token
from github.gateway import GitHubUnavailable, NotFound
from github.live import DownloadTooLarge, GitHubClient, split_repo, valid_name
from registry import templates
from registry.model import INPUT_PATTERN, REPO_PATTERN

from .artifacts import MAX_ARTIFACT_BYTES, check_artifact_size, read_member
from .base import (
    ArtifactSource,
    ArtifactTooLarge,
    Run,
    Runner,
    Started,
    Status,
    Step,
    Strategy,
    register_driver,
)

logger = logging.getLogger(__name__)

# A run's `status` -> ours. Anything else GitHub may add is treated as queued: it has not
# been seen doing anything.
_STATE = {
    "queued": "queued",
    "waiting": "queued",
    "requested": "queued",
    "pending": "queued",
    "in_progress": "in_progress",
    "completed": "completed",
}
# A completed run's `conclusion` -> ours (success, failure, cancelled, timed_out).
# startup_failure: the workflow never started (a bad file): failure. action_required: it is
# waiting for an approval nobody here can give (for example an outside contributor's workflow):
# failure. stale: it sat unstarted until GitHub gave up: timed_out. neutral: it ended without a
# verdict of its own: success. skipped: nothing ran: cancelled. Missing or unknown: failure.
_CONCLUSION = {
    "success": "success",
    "failure": "failure",
    "cancelled": "cancelled",
    "timed_out": "timed_out",
    "startup_failure": "failure",
    "action_required": "failure",
    "stale": "timed_out",
    "neutral": "success",
    "skipped": "cancelled",
}
_STEP_STATE = {**_STATE}
_STEP_CONCLUSION = {
    "success": "success",
    "failure": "failure",
    "cancelled": "cancelled",
    "skipped": "skipped",
    "neutral": "success",
    "timed_out": "failure",
}

# A re-run lists the jobs it did not run again with the times they had before
_ATTEMPT_SKEW = timedelta(minutes=1)
_RUN_ID = re.compile(r"/actions/runs/(\d+)/?")
_MESSAGE_LIMIT = 200
_NAME_LIMIT = 200
_MAX_ARTIFACT_PAGES = 3


def _setting(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _text(value: Any, limit: int = _NAME_LIMIT) -> str:
    """Untrusted text, one line, without control characters, cut at `limit`."""
    if not isinstance(value, str):
        return ""
    clean = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "\u2026"


def _run_id_of(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
        return str(int(value))
    return None


def _id_from_details(details: Mapping[str, Any]) -> str | None:
    """The run id in a 200 answer to a dispatch, by the names it may have (see the module doc)."""
    for key in ("workflow_run_id", "run_id"):
        found = _run_id_of(details.get(key))
        if found:
            return found
    for key in ("run_url", "html_url"):
        link = details.get(key)
        match = _RUN_ID.search(urlsplit(link).path) if isinstance(link, str) else None
        if match:
            return _run_id_of(match.group(1))
    return _run_id_of(details.get("id"))


def _html_url(repo: str, run_id: str, offered: Any) -> str:
    """GitHub's page for the run: the address it gave when that is on github.com, else built."""
    if isinstance(offered, str):
        parts = urlsplit(offered)
        secure = parts.scheme == "https" and parts.hostname == "github.com" and not parts.port
        if secure and _RUN_ID.search(parts.path):
            return offered
    return f"https://github.com/{repo}/actions/runs/{run_id}"


def _lookup(table: Mapping[str, str], value: Any, default: str) -> str:
    return table.get(value, default) if isinstance(value, str) else default


def _seconds(started: datetime | None, finished: datetime | None) -> int | None:
    if started is None or finished is None:
        return None
    return max(0, int((finished - started).total_seconds()))


_WORKFLOW_KEYS = {"file", "inputs", "match_run_name"}


def _templates(value: Any) -> tuple[str, ...]:
    """`match_run_name` as a tuple of templates (it may be one string or a list)."""
    if isinstance(value, str) and value:
        return (value,)
    if isinstance(value, list):
        return tuple(item for item in value if isinstance(item, str) and item)
    return ()


def plan(
    config: Mapping[str, Any],
    inputs: Mapping[str, str],
    defaults: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, str], tuple[str, ...]]:
    """(workflow file, inputs to send, run name templates) for these inputs. An input that is
    not sent (a field left at its default) chooses by its default. Raises KeyError when the
    inputs pick a workflow the runner does not have."""
    workflows = config.get("workflows")
    if isinstance(workflows, Mapping) and workflows:
        chooser = config["workflow_input"]
        value = inputs.get(chooser) or (defaults or {}).get(chooser, "")
        entry = workflows[str(value)]
        listed = [*config.get("inputs", ()), *entry.get("inputs", ())]
        limited = "inputs" in config or "inputs" in entry
        file = entry["file"]
        names = _templates(entry.get("match_run_name")) or _templates(config.get("match_run_name"))
    else:
        listed = list(config.get("inputs", ()))
        limited = "inputs" in config
        file = config["workflow"]
        names = _templates(config.get("match_run_name"))
    rename = config.get("rename") or {}
    wanted = [n for n in inputs if n in listed] if limited else list(inputs)
    sent = {str(rename.get(name, name)): str(inputs[name]) for name in wanted}
    return file, sent, names


class _Config:
    """The runner's settings as the run snapshotted them, checked before any URL is built. The
    workflow is the one `start` chose (an older run's snapshot names it in `workflow`)."""

    def __init__(self, run: Run) -> None:
        snapshot = run.strategy_snapshot
        config = snapshot.get("driver_config") or {}
        self.full_name: str = config["repo"]
        self.owner, self.repo = split_repo(self.full_name)  # NotFound if not a name
        state = getattr(run, "driver_state", None) or {}
        chosen = state.get("workflow") or config.get("workflow")
        self.workflow = valid_name(chosen)
        self.ref: str = config["ref"]
        self.job: str = config.get("job") or ""
        self.match_run_names: tuple[str, ...] = tuple(
            state.get("match_run_names") or _templates(config.get("match_run_name"))
        )
        self.rename: Mapping[str, str] = config.get("rename") or {}
        self.connection: str = snapshot.get("connection") or ""

    @property
    def base(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    def token(self) -> str:
        return connection_token(self.connection)


class _Api(GitHubClient):
    """The HTTP calls the driver makes; kept apart so tests can see the one hygiene path."""


_api = _Api()


def _check_match(value: Any, names: frozenset[str], where: str) -> None:
    if (
        not isinstance(value, str | list)
        or not _templates(value)
        or (isinstance(value, list) and len(_templates(value)) != len(value))
    ):
        raise ValueError(f"{where}: must be a template or a list of templates")
    for template in _templates(value):
        problems = templates.check(template, names)
        if problems:
            raise ValueError(f"{where}: {'; '.join(problems)}")


def _check_names(value: Any, names: frozenset[str], where: str) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{where}: must be a list of input names")
    unknown = [item for item in value if item not in names]
    if unknown:
        raise ValueError(f'{where}: "{unknown[0]}" is not an input of this strategy')


class GithubWorkflowDriver:
    key = "github_workflow"
    label = "GitHub Actions"
    capabilities = frozenset({"steps", "cancel"})
    # key -> required
    config_keys = {
        "repo": True,  # owner/name of the repository that holds the workflow
        "workflow": False,  # the workflow's file name (or `workflow_input` and `workflows`)
        "workflow_input": False,  # the input whose value picks the workflow from `workflows`
        "workflows": False,  # value -> {file, inputs, match_run_name}
        "inputs": False,  # the inputs sent to every workflow (without it: all of them)
        "rename": False,  # input -> the workflow's name for it
        "ref": True,  # the branch or tag of that repository to run it from
        "job": True,  # the job whose steps are shown as progress
        "match_run_name": False,  # fallback: how to recognise the run by its name
    }
    needs_connection = True
    executes = True
    runs_here = False

    def validate(self, strategy: Strategy, runner: Runner) -> None:
        options = runner.options
        names = strategy.input_names()
        for name in ("repo", "ref", "job"):
            value = options.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'"{name}" must be a non-empty string')
        if not REPO_PATTERN.fullmatch(options["repo"]):
            raise ValueError(f'"repo" must look like owner/name, not "{options["repo"]}"')
        if ("workflow" in options) == ("workflows" in options):
            raise ValueError('name one "workflow", or a "workflow_input" and its "workflows"')
        if "workflow" in options:
            _check_file(options["workflow"], '"workflow"')
            if "workflow_input" in options:
                raise ValueError('"workflow_input" goes with "workflows"')
        else:
            self._check_workflows(strategy, options, names)
        if "inputs" in options:
            _check_names(options["inputs"], names, "inputs")
        rename = options.get("rename", {})
        if not isinstance(rename, dict):
            raise ValueError('"rename" must be a table: input = "the workflow\'s name for it"')
        for name, other in rename.items():
            if name not in names:
                raise ValueError(f'rename: "{name}" is not an input of this strategy')
            if not isinstance(other, str) or not INPUT_PATTERN.fullmatch(other):
                raise ValueError(f"rename.{name}: must be an input name")
        if "match_run_name" in options:
            _check_match(options["match_run_name"], names, "match_run_name")

    @staticmethod
    def _check_workflows(strategy: Strategy, options: Mapping[str, Any], names) -> None:
        workflows = options["workflows"]
        if not isinstance(workflows, dict) or not workflows:
            raise ValueError('"workflows" must be a table: value = { file = "..." }')
        chooser = options.get("workflow_input")
        if not isinstance(chooser, str) or chooser not in names:
            raise ValueError('"workflow_input" must name an input of this strategy')
        for value, entry in workflows.items():
            where = f"workflows.{value}"
            if not isinstance(entry, dict):
                raise ValueError(f"{where}: must be a table")
            unknown = sorted(set(entry) - _WORKFLOW_KEYS)
            if unknown:
                raise ValueError(f'{where}: unknown key "{unknown[0]}"')
            _check_file(entry.get("file"), f"{where}.file")
            if "inputs" in entry:
                _check_names(entry["inputs"], names, f"{where}.inputs")
            if "match_run_name" in entry:
                _check_match(entry["match_run_name"], names, f"{where}.match_run_name")
        if chooser in strategy.fixed_inputs:
            offered = {strategy.fixed_inputs[chooser]}
        else:
            try:
                field = strategy.field(chooser)
            except KeyError:
                raise ValueError(
                    f'"workflow_input" {chooser} must be a choice field or a fixed input'
                ) from None
            if field.type != "choice":
                raise ValueError(f'"workflow_input" {chooser} must be a choice field')
            offered = {str(choice.value) for choice in field.choices}
        missing = sorted(offered - set(workflows))
        if missing:
            raise ValueError(f'workflows: no workflow for {chooser} = "{missing[0]}"')

    def start(self, run: Run, inputs: dict[str, str]) -> Started:
        """Dispatch the workflow once. Never retried, and never raises for what GitHub says."""
        snapshot = run.strategy_snapshot or {}
        config_table = snapshot.get("driver_config") or {}
        try:
            workflow, sent, match_names = plan(config_table, inputs, snapshot.get("input_defaults"))
        except (KeyError, TypeError):
            return Started(failure="This test has no workflow for the options chosen.")
        state = run.driver_state
        state["workflow"] = workflow
        if match_names:
            state["match_run_names"] = list(match_names)
        try:
            config = _Config(run)
        except (NotFound, KeyError, TypeError):
            return Started(
                failure="This test is not set up correctly (its repository or workflow)."
            )
        try:
            token = config.token()
        except (ImproperlyConfigured, NotImplementedError) as error:
            logger.error("no GitHub connection for run %s: %s", run.pk, type(error).__name__)
            return Started(failure="This test's GitHub connection is not available here.")
        state["inputs"] = sent
        state["dispatched_at"] = _stamp(_now())
        path = f"{config.base}/actions/workflows/{config.workflow}/dispatches"
        body = {"ref": config.ref, "inputs": sent, "return_run_details": True}
        try:
            response = _api._send("POST", path, token, json=body, raise_on_trouble=False)
        except GitHubUnavailable:
            return Started(
                failure=(
                    "GitHub could not be reached, so it is not known whether the test started. "
                    "Check the repository's Actions page before trying again."
                )
            )
        status = response.status_code
        if status >= 300 or status < 200:
            return Started(failure=self._refusal(status, response, token))
        details = _json_object(response) if status == 200 else {}
        run_id = _id_from_details(details)
        if run_id is None:
            # Accepted, but with no id: `sync` will find the run by its name
            return Started()
        state["run_id"] = run_id
        return Started(
            external_id=run_id, url=_html_url(config.full_name, run_id, details.get("html_url"))
        )

    @staticmethod
    def _refusal(status: int, response: Any, token: str) -> str:
        text = f"GitHub answered {status}."
        message = _text(_json_object(response).get("message"), _MESSAGE_LIMIT)
        if message and token not in message:
            text += f" {message}"
        return text

    # ---- following

    def _find_run(self, run: Run, config: _Config, token: str) -> tuple[str, str] | None:
        """The (id, html url) of the run a 204 dispatch started, or None while it is not seen."""
        state = run.driver_state
        dispatched = _parse(state.get("dispatched_at")) or run.created_at
        since = dispatched - timedelta(seconds=_setting("GITHUB_WORKFLOW_MATCH_SKEW_SECONDS", 10))
        response = _api._send(
            "GET",
            f"{config.base}/actions/workflows/{config.workflow}/runs",
            token,
            params={
                "event": "workflow_dispatch",
                "created": f">={_stamp(since)}",
                "per_page": 30,
            },
        )
        if response.status_code != 200:
            raise NotFound("the workflow's runs")
        rows = _json_object(response).get("workflow_runs")
        if not isinstance(rows, list):
            raise GitHubUnavailable("GitHub sent runs in an unexpected shape")
        wanted = None
        if config.match_run_names:
            values = _placeholder_values(run, state, config.rename)
            wanted = {templates.render(template, values) for template in config.match_run_names}
        candidates = []
        for row in rows:
            if not isinstance(row, dict) or _run_id_of(row.get("id")) is None:
                continue
            created = _parse(row.get("created_at"))
            if created is None or created < since or row.get("event") != "workflow_dispatch":
                continue
            if wanted is not None and not wanted & {row.get("name"), row.get("display_title")}:
                continue
            candidates.append((created, row))
        if not candidates or (wanted is None and len(candidates) > 1):
            return None
        _, row = max(candidates, key=lambda pair: pair[0])
        run_id = str(row["id"])
        return run_id, _html_url(config.full_name, run_id, row.get("html_url"))

    def _identify(self, run: Run, config: _Config, token: str) -> tuple[str, str | None, bool]:
        """(run id, url, newly found) or ("", None, False) while the run is not known."""
        state = run.driver_state
        known = _run_id_of(state.get("run_id"))
        if known:
            return known, None, False
        found = self._find_run(run, config, token)
        if found is None:
            overdue = _setting("GITHUB_WORKFLOW_MATCH_TIMEOUT_SECONDS", 300)
            dispatched = _parse(state.get("dispatched_at")) or run.created_at
            if _now() - dispatched > timedelta(seconds=overdue):
                state["match_overdue"] = True
            return "", None, False
        state["run_id"] = found[0]
        return found[0], found[1], True

    def sync(self, run: Run) -> Status:
        """The run's state, conclusion, times and the steps of the configured job.

        Raises GitHubError (NotFound, GitHubUnavailable) when GitHub cannot say; the caller
        keeps what it last saved. Steps are None when the job is not found or cannot be read.
        """
        config = _Config(run)
        token = config.token()
        run_id, _, found = self._identify(run, config, token)
        if not run_id:
            return Status(state="queued")
        run_path = f"{config.base}/actions/runs/{run_id}"
        data = _api._get_json(run_path, token, "the run")
        if not isinstance(data, dict):
            raise GitHubUnavailable("GitHub sent a run in an unexpected shape")
        state = _lookup(_STATE, data.get("status"), "queued")
        conclusion = None
        completed_at = None
        # when this attempt was asked for, which is before any of its jobs has a machine
        attempted_at = _parse(data.get("run_started_at"))
        if state == "completed":
            conclusion = _lookup(_CONCLUSION, data.get("conclusion"), "failure")
            completed_at = _parse(data.get("updated_at"))
        steps, started_at, not_started = None, None, False
        if state != "queued":
            jobs = self._jobs(run_path, token)
            if jobs is not None:
                job = _job_named(jobs, config.job)
                steps = _steps(job)
                began = _began(jobs, job, attempted_at)
                if began:
                    times = [t for t in map(_job_started_at, began) if t]
                    started_at = min(times, default=None)
                else:
                    # GitHub calls a run "in_progress" while its jobs still wait for a runner
                    not_started = True
                    if state == "in_progress":
                        state = "queued"
        return Status(
            state=state,
            conclusion=conclusion,
            steps=steps,
            started_at=started_at,
            not_started=not_started,
            completed_at=completed_at,
            external_id=run_id if found else None,
            external_url=_html_url(config.full_name, run_id, data.get("html_url"))
            if found
            else None,
        )

    @staticmethod
    def _jobs(run_path: str, token: str) -> list[dict] | None:
        """The latest attempt's jobs, or None when GitHub cannot say."""
        try:
            response = _api._send(
                "GET", f"{run_path}/jobs", token, params={"per_page": 100, "filter": "latest"}
            )
        except GitHubUnavailable:
            return None
        jobs = _json_object(response).get("jobs") if response.status_code == 200 else None
        if not isinstance(jobs, list):
            return None
        return [job for job in jobs if isinstance(job, dict)]

    def cancel(self, run: Run) -> None:
        """Ask GitHub to cancel. 202 is accepted and 409 (already over) is fine; anything else
        raises GitHubError. A run GitHub has not shown us yet cannot be cancelled."""
        config = _Config(run)
        token = config.token()
        run_id, _, _ = self._identify(run, config, token)
        if not run_id:
            raise GitHubUnavailable("GitHub has not shown this run yet, so it cannot be cancelled")
        response = _api._send(
            "POST", f"{config.base}/actions/runs/{run_id}/cancel", token, raise_on_trouble=False
        )
        if response.status_code in (202, 409):
            return
        if response.status_code == 404:
            raise NotFound("the run")
        raise GitHubUnavailable(f"GitHub answered {response.status_code}")

    def artifacts(self, run: Run) -> ArtifactSource:
        config = _Config(run)
        token = config.token()
        run_id = _run_id_of(run.driver_state.get("run_id"))
        return WorkflowArtifactSource(config, token, run_id)


def _check_file(value: Any, where: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string")
    try:
        valid_name(value)
    except NotFound:
        raise ValueError(f'{where}: "{value}" is not a workflow file name') from None


def _job_named(jobs: list, name: str) -> dict | None:
    """The job called `name`, or else the one a reusable workflow call names "<caller> / name"."""
    rows = [j for j in jobs if isinstance(j, dict) and isinstance(j.get("name"), str)]
    exact = next((j for j in rows if j["name"] == name), None)
    return exact or next((j for j in rows if j["name"].endswith(f" / {name}")), None)


def _steps(job: dict | None) -> tuple[Step, ...] | None:
    if job is None or not isinstance(job.get("steps"), list):
        return None
    rows = [row for row in job["steps"] if isinstance(row, dict)]
    rows.sort(key=lambda row: row.get("number") if isinstance(row.get("number"), int) else 0)
    steps = []
    for row in rows:
        state = _lookup(_STEP_STATE, row.get("status"), "queued")
        done = state == "completed"
        steps.append(
            Step(
                name=_text(row.get("name")) or "(unnamed step)",
                state=state,
                conclusion=(
                    _lookup(_STEP_CONCLUSION, row.get("conclusion"), "failure") if done else None
                ),
                seconds=(
                    _seconds(_parse(row.get("started_at")), _parse(row.get("completed_at")))
                    if done
                    else None
                ),
                started_at=_parse(row.get("started_at")) if state == "in_progress" else None,
            )
        )
    return tuple(steps)


def _ran(job: dict) -> bool:
    """Whether a job has been on a machine. Its `started_at` does not say: GitHub fills that in
    for a job that is still queued, and for one cancelled before any runner took it."""
    status = job.get("status")
    if status == "in_progress":
        return True
    if status != "completed" or job.get("conclusion") == "skipped":
        return False
    return bool(job.get("steps") or job.get("runner_name"))


def _job_started_at(job: dict) -> datetime | None:
    return _parse(job.get("started_at"))


def _began(jobs: list[dict], job: dict | None, attempted_at: datetime | None) -> list[dict]:
    """The jobs whose start is the run's: the configured job, so that the wait for its machine
    is not counted when a quicker job went first. Every job that ran stands in when the
    configured one is not listed, was skipped, or is left over from an earlier attempt."""

    def this_attempt(row: dict) -> bool:
        began = _job_started_at(row)
        if not _ran(row):
            return False
        return not (began and attempted_at and began < attempted_at - _ATTEMPT_SKEW)

    if job is not None and job.get("conclusion") != "skipped":
        if this_attempt(job):
            return [job]
        if job.get("status") != "completed" or not _ran(job):
            return []  # still to run
    return [row for row in jobs if this_attempt(row)]


def _placeholder_values(
    run: Run, state: Mapping[str, Any], rename: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Every name `templates.render` may be asked for. Inputs come from what was sent, under the
    strategy's own names (a renamed one is renamed back), and an input not sent is its field's
    default, as the workflow's own default would be; the pull request's values are not known to
    a driver and render empty."""
    sent = state.get("inputs") or {}
    back = {other: name for name, other in (rename or {}).items()}
    defaults = (getattr(run, "strategy_snapshot", None) or {}).get("input_defaults") or {}
    values = {f"{templates.INPUT_PREFIX}{name}": str(value) for name, value in defaults.items()}
    values.update(
        {
            f"{templates.INPUT_PREFIX}{back.get(name, name)}": str(value)
            for name, value in sent.items()
        }
    )
    values.update({name: "" for name in templates.PR_NAMES})
    values["project.key"] = str(getattr(run, "project_key", "") or "")
    values["run.id"] = str(run.pk)
    return _Defaulting(values)


class _Defaulting(dict):
    """Missing `{inputs.<name>}` render empty."""

    def __missing__(self, key: str) -> str:
        return ""


def _json_object(response: Any) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class WorkflowArtifactSource:
    """The artifacts of one run, listed when first asked and downloaded by name, once each.

    An artifact over MAX_ARTIFACT_BYTES by its listed size is never downloaded. The download
    itself is capped too, whatever the listing said. Holds the token only to make its calls.
    """

    def __init__(self, config: _Config, token: str, run_id: str | None) -> None:
        self._config, self._token, self._run_id = config, token, run_id
        self._listing: dict[str, dict[str, Any]] | None = None
        self._blobs: dict[str, bytes | None] = {}

    def __repr__(self) -> str:
        return f"<WorkflowArtifactSource run={self._run_id}>"

    def _list(self) -> dict[str, dict[str, Any]]:
        if self._listing is not None:
            return self._listing
        listing: dict[str, dict[str, Any]] = {}
        if self._run_id:
            path = f"{self._config.base}/actions/runs/{self._run_id}/artifacts"
            pages, _ = _api._get_pages(
                path, self._token, params={"per_page": 100}, max_pages=_MAX_ARTIFACT_PAGES
            )
            if pages[0].status_code != 200:
                raise NotFound("the run's artifacts")
            for page in pages:
                rows = _json_object(page).get("artifacts")
                if not isinstance(rows, list):
                    raise GitHubUnavailable("GitHub sent artifacts in an unexpected shape")
                for row in rows:
                    if not isinstance(row, dict) or row.get("expired"):
                        continue
                    name, artifact_id = row.get("name"), row.get("id")
                    if not isinstance(name, str) or _run_id_of(artifact_id) is None:
                        continue
                    kept = listing.get(name)
                    if kept is None or int(artifact_id) > int(kept["id"]):  # the newest of a name
                        listing[name] = row
        self._listing = listing
        return listing

    def names(self) -> list[str]:
        return list(self._list())

    def read(self, artifact_name: str, member_name: str, max_bytes: int) -> bytes | None:
        row = self._list().get(artifact_name)
        if row is None:
            return None
        size = row.get("size_in_bytes")
        if isinstance(size, int) and not isinstance(size, bool):
            check_artifact_size(size)  # before any download
        if artifact_name not in self._blobs:
            self._blobs[artifact_name] = self._download(row)
        blob = self._blobs[artifact_name]
        if blob is None:
            return None
        return read_member(blob, artifact_name, member_name, max_bytes)

    def _download(self, row: dict[str, Any]) -> bytes | None:
        # The address is built from the artifact's id, not taken from `archive_download_url`
        path = f"{self._config.base}/actions/artifacts/{int(row['id'])}/zip"
        try:
            return _api._download(path, self._token, MAX_ARTIFACT_BYTES)
        except DownloadTooLarge:
            raise ArtifactTooLarge("artifact is over the download limit") from None


register_driver(GithubWorkflowDriver())
