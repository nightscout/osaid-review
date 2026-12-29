"""Runs a test as a process on the machine this app runs on: someone running osaid-review on
their own computer, with the test's tooling checked out beside it. Any command that follows the
contract below will do; nothing here knows what it tests.

The contract:

* The runner names a `directory` to run in (`~` is the home folder; the environment variable
  `directory_env` names, when set, wins) and a `command` (a list of arguments, the program
  first, relative to that directory or on PATH).
* Each input is passed as `input_flag` `name=value` (for example `-f branch=main`), then
  `output_flag` and a folder of this run's own, where the command leaves its results:
  - each top-level file there is an artifact holding that file, and each top-level folder an
    artifact holding the files inside it, as a GitHub workflow would upload them, for the
    strategy's result adapter;
  - `steps.json`, kept current while it runs: `{"steps": [{"name", "status", "conclusion"}]}`
    with status queued, in_progress or completed, and conclusion success, failure, skipped,
    cancelled or null. A step in progress may also give `started_at` (ISO 8601 with a zone);
    without it the page shows no time for that step.
* Exit code 0 is success, anything else failure. SIGTERM to its process group stops it.

How it is run: detached in a session of its own, through `sh -c '"$@"; echo $? > "$EXIT"'`,
so the exit code is written to a file whoever is (or is not) waiting for it, and a later
request can read it. Its output goes to `log.txt`, next to `exit_code` and the output folder, in
LOCAL_RUNS_DIR/<run id>/. stdin is /dev/null.

It gets a small environment, never this app's: HOME, PATH, USER, LOGNAME, SHELL, LANG, LC_ALL,
LC_CTYPE, TMPDIR and SSH_AUTH_SOCK, and the names in `pass_env`. The app's secret key, database
address and GitHub tokens stay here.

Whether any of this is offered is settings.LOCAL_RUNS (off unless set when deployed, on by
default in local mode); runs.execution decides.
"""

import json
import logging
import os
import signal
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from django.conf import settings

from registry.model import INPUT_PATTERN

from .artifacts import DirectoryArtifactSource
from .base import ArtifactSource, Run, Runner, Started, Status, Step, Strategy, register_driver

logger = logging.getLogger(__name__)

BASE_ENV = (
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "SSH_AUTH_SOCK",
)
# Never handed to the command, whatever `pass_env` says
REFUSED_ENV = ("SECRET_KEY", "DATABASE_URL", "SESSION_TOKEN_KEY")
WRAPPER = '"$@"; echo $? > "$OSAID_EXIT_FILE"'
STEPS_FILE = "steps.json"
MAX_STEPS_BYTES = 256 * 1024
MAX_STEPS = 100
_STEP_STATES = ("queued", "in_progress", "completed")
_STEP_CONCLUSIONS = ("success", "failure", "skipped", "cancelled")
_NAME_LIMIT = 200


def _now() -> datetime:
    return datetime.now(UTC)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def runs_dir() -> Path:
    return Path(settings.LOCAL_RUNS_DIR)


def work_dir(run: Run) -> Path:
    return runs_dir() / str(int(run.pk))


def directory(options: Mapping[str, Any]) -> Path:
    """Where the command runs: the `directory_env` variable when it is set, else `directory`."""
    named = options.get("directory_env")
    chosen = os.environ.get(named, "") if isinstance(named, str) and named else ""
    return Path(chosen or str(options.get("directory", ""))).expanduser()


def environment(options: Mapping[str, Any]) -> dict[str, str]:
    names = [*BASE_ENV, *(options.get("pass_env") or ())]
    return {
        name: os.environ[name]
        for name in names
        if name in os.environ and name not in REFUSED_ENV and not name.startswith("GITHUB_")
    }


def arguments(options: Mapping[str, Any], inputs: Mapping[str, str], output: Path) -> list[str]:
    args = [str(part) for part in options["command"]]
    flag = options.get("input_flag")
    for name, value in inputs.items():
        pair = f"{name}={value}"
        args += [flag, pair] if flag else [pair]
    if options.get("output_flag"):
        args += [str(options["output_flag"]), str(output)]
    return args


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    clean = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    return clean if len(clean) <= _NAME_LIMIT else clean[: _NAME_LIMIT - 1].rstrip() + "…"


def read_steps(path: Path) -> tuple[Step, ...] | None:
    """The steps the command wrote, or None when there are none it can be held to."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_STEPS_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    rows = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    steps = []
    for row in rows[:MAX_STEPS]:
        if not isinstance(row, dict):
            continue
        state = row.get("status") if row.get("status") in _STEP_STATES else "queued"
        conclusion = row.get("conclusion") if row.get("conclusion") in _STEP_CONCLUSIONS else None
        if state == "completed" and conclusion is None:
            conclusion = "failure"
        steps.append(
            Step(
                name=_text(row.get("name")) or "(unnamed step)",
                state=state,
                conclusion=conclusion if state == "completed" else None,
                started_at=_parse(row.get("started_at")) if state == "in_progress" else None,
            )
        )
    return tuple(steps)


def _alive(pid: int) -> bool:
    """Whether the process is still running. Reaps it when it is this process's child (a
    finished child would otherwise look alive as a zombie)."""
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass  # started by another process of this app: ask the system
    except OSError:
        return False
    else:
        return done == 0
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _exit_code(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return int(text) if text.lstrip("-").isdigit() else None


class LocalProcessDriver:
    key = "local_process"
    label = "This computer"
    capabilities = frozenset({"steps", "cancel"})
    # key -> required
    config_keys = {
        "directory": True,  # where to run, `~` allowed
        "directory_env": False,  # an environment variable that, when set, names it instead
        "command": True,  # the program and its first arguments
        "input_flag": False,  # each input goes as this flag and name=value
        "output_flag": False,  # then this flag and the run's output folder
        "pass_env": False,  # more environment variables the command may see
    }
    needs_connection = False
    executes = True
    runs_here = True

    def validate(self, strategy: Strategy, runner: Runner) -> None:
        options = runner.options
        if not isinstance(options.get("directory"), str) or not options["directory"].strip():
            raise ValueError('"directory" must be a non-empty string')
        command = options.get("command")
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(part, str) and part for part in command)
        ):
            raise ValueError('"command" must be a list of arguments, the program first')
        for name in ("directory_env", "input_flag", "output_flag"):
            if name in options and (
                not isinstance(options[name], str) or not options[name].strip()
            ):
                raise ValueError(f'"{name}" must be a non-empty string')
        passed = options.get("pass_env", [])
        if not isinstance(passed, list) or not all(isinstance(n, str) for n in passed):
            raise ValueError('"pass_env" must be a list of environment variable names')
        refused = [n for n in passed if n in REFUSED_ENV or n.startswith("GITHUB_")]
        if refused:
            raise ValueError(f'pass_env: "{refused[0]}" is this app\'s own and is never passed on')
        bad = [n for n in strategy.input_names() if not INPUT_PATTERN.fullmatch(n)]
        if bad:
            raise ValueError(f'input "{bad[0]}" cannot be passed as name=value')

    def start(self, run: Run, inputs: dict[str, str]) -> Started:
        options = (run.strategy_snapshot or {}).get("driver_config") or {}
        try:
            where = directory(options)
            if not where.is_dir():
                return Started(
                    failure=(
                        f"This computer is not set up for this test: there is no folder {where}."
                    )
                )
            work = work_dir(run)
            output = work / "output"
            output.mkdir(parents=True, exist_ok=True)
            args = arguments(options, inputs, output)
            env = environment(options)
            env["OSAID_EXIT_FILE"] = str(work / "exit_code")
            with open(work / "log.txt", "ab") as log:
                # The program is the runner's, from the reviewed config. The inputs are separate
                # arguments: the shell only expands "$@", it never reads them as shell.
                process = subprocess.Popen(  # noqa: S603
                    ["/bin/sh", "-c", WRAPPER, "osaid-local-run", *args],
                    cwd=where,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except (KeyError, TypeError):
            return Started(failure="This test is not set up correctly (its command).")
        except OSError as error:
            logger.warning("local run %s did not start: %s", run.pk, type(error).__name__)
            return Started(failure="The test could not be started on this computer.")
        state = run.driver_state
        state["pid"] = process.pid
        state["started_at"] = _now().isoformat()
        state["inputs"] = {str(k): str(v) for k, v in inputs.items()}
        return Started(external_id=f"local-{run.pk}", url=None)

    def sync(self, run: Run) -> Status:
        state = run.driver_state
        work = work_dir(run)
        steps = read_steps(work / "output" / STEPS_FILE)
        started = _parse(state.get("started_at"))
        code = _exit_code(work / "exit_code")
        if code is not None:
            if "completed_at" not in state:
                state["completed_at"] = _now().isoformat()
            if state.get("cancelled"):
                conclusion = "cancelled"
            else:
                conclusion = "success" if code == 0 else "failure"
            return Status(
                state="completed",
                conclusion=conclusion,
                steps=steps,
                started_at=started,
                completed_at=_parse(state.get("completed_at")),
            )
        pid = state.get("pid")
        if isinstance(pid, int) and pid > 0 and _alive(pid):
            return Status(state="in_progress", steps=steps, started_at=started)
        # gone without saying how it ended (killed, or the machine restarted)
        if "completed_at" not in state:
            state["completed_at"] = _now().isoformat()
        return Status(
            state="completed",
            conclusion="cancelled" if state.get("cancelled") else "failure",
            steps=steps,
            started_at=started,
            completed_at=_parse(state.get("completed_at")),
        )

    def cancel(self, run: Run) -> None:
        state = run.driver_state
        pid = state.get("pid")
        state["cancelled"] = True
        if not isinstance(pid, int) or pid <= 0:
            return
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            return

    def artifacts(self, run: Run) -> ArtifactSource:
        return DirectoryArtifactSource(work_dir(run) / "output")


register_driver(LocalProcessDriver())
