"""Who fills the form: the `claude` command (Claude Code, run as the test machines run it), or in
offline local mode a stand-in that invents a plausible answer.

`claude -p` is run in the autofill's work folder with the flags the test machines' CI uses for an
agent that only reads, and more locks: it may only read files (Read, Glob, Grep, confined to the
work folder), loads no settings, plugins' commands or MCP servers, keeps no session, and stops at
MAX_TURNS turns, MAX_BUDGET_USD dollars or TIMEOUT_SECONDS seconds, whichever comes first (the
last kills its process group). Its environment is CLAUDE_ENV, plus CLAUDE_CODE_OAUTH_TOKEN when the
server has one, and nothing else: not this app's secrets, database address or GitHub tokens, and
not the variables of a Claude Code session the server itself may be running in. Without the
token, the command signs in with its own login on this computer, which needs HOME.
"""

import json
import logging
import os
import random
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from django.conf import settings

from osaid_review.localmode import LIVE_READ, OFFLINE

from .stream import StreamReader

logger = logging.getLogger(__name__)

CLAUDE = "claude"
FAKE = "fake"

TIMEOUT_SECONDS = 600
TIMEOUT_MINUTES = TIMEOUT_SECONDS // 60
MAX_TURNS = 40
MAX_BUDGET_USD = "3"
TOOLS = "Read,Glob,Grep"
# What the claude command's environment may hold, and CLAUDE_CODE_OAUTH_TOKEN
CLAUDE_ENV = ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")
# The offline stand-in takes about this long, in steps, so its waiting page can be seen
FAKE_STEP_SECONDS = 2.5


class AutofillError(Exception):
    """The session failed, with a sentence of our own for the person (never the tool's words),
    and what it had used by then when that is known."""

    def __init__(self, message: str, usage: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.usage = usage or {}


@dataclass(frozen=True)
class Job:
    """One session's work: where, what to answer, and how to say so."""

    work: Path
    schema: dict[str, Any]
    system_prompt: str
    first_message: str
    model: str
    title: str
    defaults: dict[str, Any]  # input -> the form's default for this repository
    instructions: str  # the input the testing agent follows, "" when the form has none
    changed_files: tuple[str, ...]


class Trace(Protocol):
    def add(self, entry: dict[str, Any]) -> None: ...


def active() -> str:
    """The backend this server uses for new autofills: "claude", "fake", or "" when autofill is
    off (no Autofill button anywhere)."""
    choice = settings.AUTOFILL_BACKEND
    if choice == "off":
        return ""
    if choice in (CLAUDE, FAKE):
        return choice
    if settings.LOCAL_MODE == OFFLINE:
        return FAKE
    if settings.LOCAL_MODE == LIVE_READ:
        return CLAUDE if shutil.which(CLAUDE) else ""
    return CLAUDE if settings.CLAUDE_CODE_OAUTH_TOKEN else ""


def model_for(backend: str) -> str:
    return settings.AUTOFILL_MODEL if backend == CLAUDE else "stand-in"


# ---------------------------------------------------------------- claude


def claude_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in CLAUDE_ENV if name in os.environ}
    token = getattr(settings, "CLAUDE_CODE_OAUTH_TOKEN", "")
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def claude_command(program: str, job: Job) -> list[str]:
    return [
        program,
        "-p",
        job.first_message,
        "--model",
        job.model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        json.dumps(job.schema, separators=(",", ":")),
        "--append-system-prompt",
        job.system_prompt,
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--tools",
        TOOLS,
        "--allowedTools",
        TOOLS,
        "--restricted",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-turns",
        str(MAX_TURNS),
        "--max-budget-usd",
        MAX_BUDGET_USD,
    ]


# How the result event's subtype is said, when it is not a success
ENDINGS = {
    "error_max_turns": f"It used its {MAX_TURNS} turns without finishing.",
    "error_max_budget_usd": f"It reached its ${MAX_BUDGET_USD} budget without finishing.",
    "error_during_execution": "Claude Code stopped with an error.",
}


def _stop(process: subprocess.Popen, stopped: threading.Event) -> None:
    """The timeout: the whole process group, politely, then for good."""
    stopped.set()
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 0)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            process.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


class ClaudeBackend:
    key = CLAUDE
    needs_code = True

    def run(self, job: Job, trace: Trace) -> tuple[Any, dict[str, Any]]:
        env = claude_env()
        program = shutil.which(CLAUDE, path=env.get("PATH"))
        if not program:
            raise AutofillError("The claude command is not installed on this server.")
        reader = StreamReader(root=str(job.work))
        stopped = threading.Event()
        with (
            open(job.work / "stream.jsonl", "w", encoding="utf-8") as raw,
            open(job.work / "claude-stderr.txt", "wb") as errors,
        ):
            try:
                # The program is found on PATH; every argument is ours or the config's, and the
                # pull request's text reaches it only inside the prompt's own argument
                process = subprocess.Popen(  # noqa: S603
                    claude_command(program, job),
                    cwd=job.work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as error:
                logger.warning("autofill: claude did not start: %s", type(error).__name__)
                raise AutofillError("The claude command could not be started.") from None
            timer = threading.Timer(TIMEOUT_SECONDS, _stop, args=(process, stopped))
            timer.daemon = True
            timer.start()
            try:
                for line in process.stdout or ():
                    raw.write(line)
                    for entry in reader.feed(line):
                        trace.add(entry)
                code = process.wait()
            except Exception:  # the row was given to another session (tasks.runner.Lost), say
                _stop(process, stopped)
                raise
            finally:
                timer.cancel()
        if stopped.is_set():
            raise AutofillError(f"It took longer than {TIMEOUT_MINUTES} minutes and was stopped.")
        # The account's usage limit: the session ends having read nothing, its result event a
        # "success" (stream.py's limit_hit catches it), so it is named and not blamed on the form.
        if reader.limit_hit:
            logger.warning("autofill: claude hit its usage limit (exit %s)", code)
            raise AutofillError(
                "Claude Code hit its usage limit before it could fill in the form. "
                "Try again once the limit resets.",
                reader.usage,
            )
        result = reader.result
        if result is None:
            logger.warning("autofill: claude ended (exit %s) without a result", code)
            raise AutofillError("Claude Code ended without an answer. The server's log says more.")
        subtype = str(result.get("subtype") or "")
        if result.get("is_error") or subtype != "success":
            raise AutofillError(
                ENDINGS.get(subtype, "Claude Code ended with an error."), reader.usage
            )
        if not isinstance(reader.answer, dict):
            raise AutofillError("Claude Code finished without filling in the form.", reader.usage)
        return reader.answer, reader.usage


# ---------------------------------------------------------------- the offline stand-in


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def canned_instructions(title: str, changed: tuple[str, ...], limit: int) -> str:
    """A plausible "What to test", made from the title alone: the stand-in reads no code."""
    where = Path(changed[0]).stem if changed else "the screen this pull request changes"
    text = (
        f'1. Open {where}, which "{title}" changes. Screenshot it.\n'
        "2. Do what the pull request describes there. Passing: the new behaviour; failing: the "
        "old one or an error. Screenshot the result.\n"
        f"Must reach: {where} after step 2.\n"
        "If you cannot reach it, the verdict is inconclusive, not works."
    )
    return text[:limit]


def invented_usage(turns: int) -> dict[str, Any]:
    """Plausible token counts and a cost for the stand-in, in the keys the CLI reports. All
    invented: the cost is these tokens at made-up rates per million (5, 6.25, 0.5 and 25)."""
    tokens = {
        "input_tokens": random.randint(8, 40),  # noqa: S311  (not a secret)
        "cache_creation_input_tokens": random.randint(15_000, 40_000),  # noqa: S311
        "cache_read_input_tokens": random.randint(60_000, 180_000),  # noqa: S311
        "output_tokens": random.randint(1_500, 5_000),  # noqa: S311
    }
    cost = (
        tokens["input_tokens"] * 5
        + tokens["cache_creation_input_tokens"] * 6.25
        + tokens["cache_read_input_tokens"] * 0.5
        + tokens["output_tokens"] * 25
    ) / 1_000_000
    return {
        "turns": turns,
        "duration_ms": random.randint(15_000, 40_000),  # noqa: S311
        "total_cost_usd": round(cost, 7),
        "tool_calls": turns - 1,
        **tokens,
    }


class FakeBackend:
    """Offline local mode's stand-in. It reads nothing, pauses through a few invented steps, and
    answers with the form's defaults and a canned "What to test", through the same checks."""

    key = FAKE
    needs_code = False

    def run(self, job: Job, trace: Trace) -> tuple[Any, dict[str, Any]]:
        word = next((w for w in job.title.split() if len(w) > 4), job.title[:20] or "change")
        first = job.changed_files[0] if job.changed_files else "README.md"
        steps = [
            {"kind": "start", "text": "Started the offline stand-in"},
            {"kind": "tool", "tool": "Read", "text": "Read context/pr.md"},
            {"kind": "tool", "tool": "Read", "text": "Read context/pr.diff"},
            {"kind": "tool", "tool": "Grep", "text": f"Searched '{word.strip(chr(34))}'"},
            {"kind": "tool", "tool": "Read", "text": f"Read {first}"},
        ]
        for step in steps:
            _pause(FAKE_STEP_SECONDS * random.uniform(0.6, 1.0))  # noqa: S311  (not a secret)
            trace.add(step)
        inputs = dict(job.defaults)
        reasons = {name: "Left at the default (offline stand-in)." for name in inputs}
        if job.instructions:
            limit = int(
                job.schema["properties"]["inputs"]["properties"][job.instructions].get(
                    "maxLength", 2000
                )
            )
            inputs[job.instructions] = canned_instructions(job.title, job.changed_files, limit)
            reasons[job.instructions] = "Invented offline from the title: no code was read."
        trace.add({"kind": "tool", "tool": "StructuredOutput", "text": "Filled in the form"})
        return {"inputs": inputs, "reasons": reasons}, invented_usage(len(steps))


BACKENDS = {CLAUDE: ClaudeBackend(), FAKE: FakeBackend()}


def get(key: str):
    try:
        return BACKENDS[key]
    except KeyError:
        raise AutofillError("This autofill's backend is not available here.") from None
