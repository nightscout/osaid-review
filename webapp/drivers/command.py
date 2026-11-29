"""A way to run a test that runs nothing: it hands the person a command to paste into a terminal
on their own computer, which fetches what the test needs and runs it there, with their own
access. No run is recorded and no limit applies; the person's machine is theirs.

The runner gives `setup` (shell lines run first, as written: a clone, an install) and `command`
(the program and its first arguments). Each input follows as `input_flag` `name=value`. Every
value is quoted for the shell, so a title or branch name is never read as shell.
"""

import shlex
from collections.abc import Mapping
from typing import Any

from registry.model import INPUT_PATTERN

from .base import Runner, Strategy, register_driver

CONTINUATION = " && \\\n  "


def script(options: Mapping[str, Any], inputs: Mapping[str, str]) -> str:
    """The command to paste: the setup lines, then the command with each input, joined so a
    failure stops what follows."""
    command = [shlex.quote(str(part)) for part in options["command"]]
    flag = options.get("input_flag")
    for name, value in inputs.items():
        pair = shlex.quote(f"{name}={value}")
        command += [shlex.quote(str(flag)), pair] if flag else [pair]
    lines = [str(line) for line in options.get("setup", ())]
    lines.append(" ".join(command))
    return CONTINUATION.join(lines)


class CommandDriver:
    key = "command"
    label = "Command to copy"
    capabilities: frozenset[str] = frozenset()
    # key -> required
    config_keys = {
        "setup": False,  # shell lines run first, as written
        "command": True,  # the program and its first arguments
        "input_flag": False,  # each input goes as this flag and name=value
    }
    needs_connection = False
    executes = False
    runs_here = False

    def validate(self, strategy: Strategy, runner: Runner) -> None:
        options = runner.options
        command = options.get("command")
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(part, str) and part for part in command)
        ):
            raise ValueError('"command" must be a list of arguments, the program first')
        setup = options.get("setup", [])
        if not isinstance(setup, list) or not all(isinstance(line, str) and line for line in setup):
            raise ValueError('"setup" must be a list of shell lines')
        if "input_flag" in options and (
            not isinstance(options["input_flag"], str) or not options["input_flag"].strip()
        ):
            raise ValueError('"input_flag" must be a non-empty string')
        bad = [n for n in strategy.input_names() if not INPUT_PATTERN.fullmatch(n)]
        if bad:
            raise ValueError(f'input "{bad[0]}" cannot be passed as name=value')

    def script(self, runner: Runner, inputs: Mapping[str, str]) -> str:
        return script(runner.options, inputs)


register_driver(CommandDriver())
