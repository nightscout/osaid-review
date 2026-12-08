"""Reading `claude -p --output-format stream-json --verbose`, one JSON object a line, into the
autofill's trace and its answer.

The events it reads (every other kind, and anything unreadable, is skipped):

    {"type": "system", "subtype": "init", "model", "claude_code_version", ...}
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name", "input"},
                                                  {"type": "text", "text"}, ...]}}
    {"type": "user", "message": {"content": [{"type": "tool_result", "is_error", "content"}]}}
    {"type": "result", "subtype": "success" | "error_...", "is_error", "num_turns",
     "duration_ms", "total_cost_usd", "usage": {...}, "structured_output": {...}}

With --json-schema the answer is the input of a call to the StructuredOutput tool, and the result
event repeats it as `structured_output` (and as JSON text in `result`). The trace keeps a short
readable line for each tool call and the agent's own words, never the files it read.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

ANSWER_TOOL = "StructuredOutput"
TEXT_MAX = 600
LINE_MAX = 160
USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)

# Claude Code's own words when the account's usage limit is hit, e.g. "You've hit your weekly
# limit · resets 12am (UTC)": the session ends right there, its result event a "success" that
# read nothing, so the run is failed as the limit being hit rather than as the form's fault.
LIMIT_HIT = re.compile(r"hit (?:your|the) (?:\w+ )?limit|usage limit", re.IGNORECASE)


def short(text: Any, limit: int = LINE_MAX) -> str:
    """One line, at most `limit` characters."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def shown_path(path: Any, root: str = "") -> str:
    """A path as the page shows it: inside the work folder, the code's own path; a long one keeps
    its first folder and its file name ("Sources/…/FillTubingView.swift")."""
    text = str(path or "")
    if root and text.startswith(root.rstrip("/") + "/"):
        text = text[len(root.rstrip("/")) + 1 :]
    text = text.removeprefix("code/")
    parts = PurePosixPath(text).parts
    if len(text) > 60 and len(parts) > 2:
        text = f"{parts[0]}/…/{parts[-1]}"
    return short(text, 90)


def describe(name: str, given: Any, root: str = "") -> str:
    """ "Read Sources/…/X.swift", "Searched 'Resume delivery'", "Listed **/*Fill*.swift" """
    given = given if isinstance(given, dict) else {}
    if name == "Read":
        return f"Read {shown_path(given.get('file_path'), root)}"
    if name == "Grep":
        where = given.get("path") or given.get("glob")
        inside = f" in {shown_path(where, root)}" if where else ""
        return f"Searched '{short(given.get('pattern', ''), 60)}'{inside}"
    if name == "Glob":
        where = f" in {shown_path(given.get('path'), root)}" if given.get("path") else ""
        return f"Listed {short(given.get('pattern', ''), 60)}{where}"
    if name == ANSWER_TOOL:
        return "Filled in the form"
    return f"{short(name, 40)}"


@dataclass
class StreamReader:
    """Feed it the stream line by line; it gives back the trace entries each line makes, and keeps
    the session's result and answer."""

    root: str = ""  # the work folder, taken off the paths it shows
    model: str = ""
    result: dict[str, Any] | None = None
    answer: Any = None
    tool_calls: int = 0
    limit_hit: bool = False  # the account's usage limit was hit (LIMIT_HIT)
    errors: list[str] = field(default_factory=list)

    def feed(self, line: str) -> list[dict[str, Any]]:
        try:
            event = json.loads(line)
        except ValueError:
            return []
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self.model = str(event.get("model") or "")
            version = short(event.get("claude_code_version") or "?", 20)
            return [
                {
                    "kind": "start",
                    "text": f"Started {short(self.model, 60)} (Claude Code {version})",
                }
            ]
        if kind == "assistant":
            return self._assistant(event)
        if kind == "user":
            return self._tool_errors(event)
        if kind == "result":
            return self._result(event)
        return []

    def _content(self, event: dict[str, Any]) -> list[Any]:
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        return content if isinstance(content, list) else []

    def _assistant(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        entries = []
        for block in self._content(event):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = str(block.get("name") or "")
                given = block.get("input")
                if name == ANSWER_TOOL:
                    self.answer = given
                else:
                    self.tool_calls += 1
                entry = {
                    "kind": "tool",
                    "tool": short(name, 40),
                    "text": describe(name, given, self.root),
                }
                entries.append(entry)
            elif block.get("type") == "text" and str(block.get("text") or "").strip():
                if LIMIT_HIT.search(str(block["text"])):
                    self.limit_hit = True
                entries.append({"kind": "text", "text": short(block["text"], TEXT_MAX)})
        return entries

    def _tool_errors(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        entries = []
        for block in self._content(event):
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("is_error")
            ):
                body = block.get("content")
                if isinstance(body, list):
                    body = " ".join(
                        str(part.get("text", "")) for part in body if isinstance(part, dict)
                    )
                if LIMIT_HIT.search(str(body)):
                    self.limit_hit = True
                entries.append({"kind": "tool_error", "text": short(body, 240)})
        return entries

    def _result(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        self.result = event
        structured = event.get("structured_output")
        if structured is not None:
            self.answer = structured
        cost = event.get("total_cost_usd")
        ending = short(event.get("subtype") or "?", 40)
        said = f"Finished: {ending}, {event.get('num_turns', '?')} turns"
        if isinstance(cost, int | float):
            said += f", ${cost:.2f}"
        return [{"kind": "result", "text": said}]

    @property
    def usage(self) -> dict[str, Any]:
        """Turns, tokens and cost from the result event: what the row's `usage` keeps."""
        if self.result is None:
            return {"tool_calls": self.tool_calls}
        found: dict[str, Any] = {
            "turns": self.result.get("num_turns"),
            "duration_ms": self.result.get("duration_ms"),
            "total_cost_usd": self.result.get("total_cost_usd"),
            "tool_calls": self.tool_calls,
        }
        tokens = self.result.get("usage")
        if isinstance(tokens, dict):
            found.update({key: tokens.get(key) for key in USAGE_KEYS if key in tokens})
        return {key: value for key, value in found.items() if value is not None}
