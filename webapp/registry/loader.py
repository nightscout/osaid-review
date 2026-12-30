"""Reads config/projects.toml and checks all of it.

Every problem found is collected, each named by where it is in the file, and raised together
as one ImproperlyConfigured, so a bad config is fixed in one pass rather than one error at a
time. Nothing is returned unless the whole file is valid.
"""

import difflib
import re
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

import adapters
import drivers

from . import templates
from .model import (
    BRANCH_PATTERN,
    DEFAULT_LIMIT_HOURS,
    DISCOVER_MODES,
    FIELD_TYPES,
    INPUT_PATTERN,
    KEY_PATTERN,
    MAX_LIMIT_HOURS,
    MAX_TEST_PATH_LENGTH,
    MAX_TEST_PATHS,
    PERMISSIONS,
    REPO_PATTERN,
    ROLES,
    AccessRule,
    AutofillSetup,
    Choice,
    Connection,
    Field,
    Project,
    Registry,
    ReviewSettings,
    RunCommentSettings,
    Runner,
    StatusCommentSettings,
    Strategy,
)

TEAM_PATTERN = REPO_PATTERN  # org/slug looks like owner/name

TOP_KEYS = {"connections", "projects"}
CONNECTION_KEYS = {"default", "description", "comments"}
PROJECT_KEYS = {
    "name",
    "access",
    "root",
    "base_branch",
    "discover",
    "extra_repos",
    "forks",
    "test_paths",
    "strategies",
    "review",
    "run_comments",
    "status_comments",
}
RUN_COMMENT_KEYS = {"post", "inline_images"}
STATUS_COMMENT_KEYS = {"post", "report"}
OWNER_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
OWNER_OR_ALL_PATTERN = re.compile(rf"\*|{OWNER_PATTERN.pattern}")
REVIEW_KEYS = {"preset", "auto", "comment"}
PRESET_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
RULE_KEYS = {"team", "permission", "repo"}
STRATEGY_KEYS = {
    "label",
    "summary",
    "only_repos",
    "only_roles",
    "result",
    "pr_inputs",
    "fixed_inputs",
    "fields",
    "runners",
    "autofill",
}
AUTOFILL_KEYS = {"facts", "rail_button"}
# A runner's own keys, beside the ones its driver adds. A strategy with one way to run may write
# them in its own table instead of under `runners` (its runner is then called "default").
RUNNER_KEYS = {
    "label",
    "help",
    "runs_on",
    "typical_minutes",
    "max_per_user",
    "limit_hours",
    "can_read_private",
    "driver",
    "connection",
    "max_active",  # not a setting: known only so that it is refused with the reason
}
SHORTHAND_RUNNER_KEY = "default"
# Only a runner that runs something itself has a duration and limits
EXECUTING_KEYS = {"typical_minutes", "max_active", "max_per_user", "limit_hours"}
# Keys that were renamed: an old file is told the new name rather than that the key is unknown
RENAMED_KEYS = {
    "max_per_user_per_day": (
        'renamed to "max_per_user"; "limit_hours" sets how many hours it counts over '
        f"(default {DEFAULT_LIMIT_HOURS})"
    )
}
# How many runs go at once is not configured (runs/limits.py)
NO_MAX_ACTIVE = (
    "not a setting: GitHub Actions queues its runs itself, and this computer runs one test at "
    "a time"
)
FIELD_KEYS = {"input", "label", "type", "help", "default", "required", "show_if"}
FIELD_KEYS |= {"only_repos", "only_roles"}
FIELD_TYPE_KEYS = {
    "text": {"max_length"},
    "number": {"min", "max"},
    "choice": {"choices"},
    "bool": set(),
    "branch": set(),
}
CHOICE_KEYS = {"value", "label", "only_repos", "only_roles", "except_repos", "formerly"}


def config_dir() -> Path:
    """The folder of the shipped config, which an autofill's `facts` file is relative to."""
    return Path(settings.BASE_DIR) / "config"


def facts_file(setup: AutofillSetup) -> Path:
    return config_dir() / setup.facts


def display_path(path: Path) -> str:
    """The path as people know it: relative to the repository's top when it is inside it."""
    try:
        return str(path.resolve().relative_to(settings.REPO_DIR))
    except ValueError:
        return str(path)


class _Problems:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    def add(self, location: str, message: str) -> None:
        self.items.append((location, message))

    def __len__(self) -> int:
        return len(self.items)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _suggest(name: str, known: Iterable[str]) -> str:
    close = difflib.get_close_matches(name, sorted(known), n=1)
    return f' (did you mean "{close[0]}"?)' if close else ""


def _table(p: _Problems, value: object, location: str) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        p.add(location, "must be a table")
        return None
    return value


def _check_keys(
    p: _Problems, table: Mapping[str, Any], location: str, allowed: set[str], noun: str = "key"
) -> None:
    for name in table:
        if name in RENAMED_KEYS:
            p.add(f"{location}.{name}", RENAMED_KEYS[name])
        elif name not in allowed:
            p.add(location, f'unknown {noun} "{name}"{_suggest(name, allowed)}')


def _get_str(
    p: _Problems, table: Mapping[str, Any], location: str, key: str, *, required: bool = True
) -> str:
    if key not in table:
        if required:
            p.add(location, f'missing "{key}"')
        return ""
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        p.add(f"{location}.{key}", "must be a non-empty string")
        return ""
    return value


def _get_bool(p: _Problems, table: Mapping[str, Any], location: str, key: str, default: bool):
    value = table.get(key, default)
    if not isinstance(value, bool):
        p.add(f"{location}.{key}", "must be true or false")
        return default
    return value


def _get_int(
    p: _Problems,
    table: Mapping[str, Any],
    location: str,
    key: str,
    *,
    minimum: int = 1,
    maximum: int | None = None,
    default: int | None = None,
) -> int:
    """A whole number of at least `minimum` (and at most `maximum`); `default` when the key may
    be left out."""
    if key not in table:
        if default is None:
            p.add(location, f'missing "{key}"')
            return minimum
        return default
    value = table[key]
    if not _is_int(value) or value < minimum or (maximum is not None and value > maximum):
        words = f"{minimum} or more" if maximum is None else f"from {minimum} to {maximum}"
        p.add(f"{location}.{key}", f"must be a whole number, {words}")
        return minimum if default is None else default
    return value


def _str_list(
    p: _Problems,
    table: Mapping[str, Any],
    location: str,
    key: str,
    *,
    pattern=None,
    choices: tuple[str, ...] | None = None,
    what: str = "a string",
) -> tuple[str, ...]:
    if key not in table:
        return ()
    value = table[key]
    where = f"{location}.{key}"
    if not isinstance(value, list):
        p.add(where, "must be a list")
        return ()
    items = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            p.add(f"{where}[{index}]", f"must be {what}")
        elif pattern is not None and not pattern.fullmatch(item):
            p.add(f"{where}[{index}]", f'"{item}" must be {what}')
        elif choices is not None and item not in choices:
            p.add(f"{where}[{index}]", f'"{item}" must be one of: {", ".join(choices)}')
        else:
            items.append(item)
    return tuple(items)


def _repo_list(p: _Problems, table: Mapping[str, Any], location: str, key: str):
    return _str_list(p, table, location, key, pattern=REPO_PATTERN, what="a repository, owner/name")


# ---------------------------------------------------------------- connections


def _connections(p: _Problems, raw: object) -> tuple[Connection, ...]:
    table = _table(p, raw, "connections")
    if table is None:
        return ()
    found = []
    for name, body in table.items():
        location = f"connections.{name}"
        if not KEY_PATTERN.fullmatch(name):
            p.add(location, "the name must be lowercase letters, digits and hyphens")
        body = _table(p, body, location)
        if body is None:
            continue
        _check_keys(p, body, location, CONNECTION_KEYS)
        description = body.get("description", "")
        if not isinstance(description, str):
            p.add(f"{location}.description", "must be a string")
            description = ""
        default = _get_bool(p, body, location, "default", False)
        comments = _get_bool(p, body, location, "comments", False)
        if default and comments:
            p.add(
                location,
                "the default connection signs people in and only reads; comments = true is for "
                "a separate bot App",
            )
        found.append(Connection(name, default, description, comments))
    defaults = [c.name for c in found if c.default]
    if len(defaults) != 1:
        p.add(
            "connections", f"exactly one connection must have default = true, found {len(defaults)}"
        )
    commenters = [c.name for c in found if c.comments]
    if len(commenters) > 1:
        p.add("connections", f"at most one connection may have comments = true, found {commenters}")
    return tuple(found)


# ---------------------------------------------------------------- projects


def _access(p: _Problems, table: Mapping[str, Any], location: str, root: str):
    if "access" not in table:
        p.add(location, 'missing "access" (use [] to let nobody start tests)')
        return ()
    raw = table["access"]
    where = f"{location}.access"
    if not isinstance(raw, list):
        p.add(where, "must be a list of rules")
        return ()
    rules = []
    for index, item in enumerate(raw):
        rule_at = f"{where}[{index}]"
        rule = _table(p, item, rule_at)
        if rule is None:
            continue
        _check_keys(p, rule, rule_at, RULE_KEYS)
        has_team, has_permission = "team" in rule, "permission" in rule
        if has_team == has_permission:
            p.add(rule_at, 'a rule has either "team" or "permission", and not both')
            continue
        if has_team:
            if "repo" in rule:
                p.add(rule_at, '"repo" goes with "permission", not "team"')
            team = rule["team"]
            if not isinstance(team, str) or not TEAM_PATTERN.fullmatch(team):
                p.add(f"{rule_at}.team", 'must look like "org/slug"')
            else:
                rules.append(AccessRule(team=team))
            continue
        level = rule["permission"]
        if level not in PERMISSIONS:
            p.add(f"{rule_at}.permission", f"must be one of: {', '.join(PERMISSIONS)}")
            continue
        repo = rule.get("repo", root)
        if not isinstance(repo, str) or not REPO_PATTERN.fullmatch(repo):
            p.add(f"{rule_at}.repo", 'must look like "owner/name"')
            continue
        rules.append(AccessRule(permission=level, repo=repo))
    return tuple(rules)


def _test_paths(p: _Problems, table: Mapping[str, Any], location: str) -> tuple[str, ...]:
    if "test_paths" not in table:
        return ()
    where = f"{location}.test_paths"
    raw = table["test_paths"]
    if not isinstance(raw, list):
        p.add(where, "must be a list of patterns")
        return ()
    if len(raw) > MAX_TEST_PATHS:
        p.add(where, f"at most {MAX_TEST_PATHS} patterns")
        return ()
    found = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            p.add(f"{where}[{index}]", "must be a non-empty string")
        elif len(item) > MAX_TEST_PATH_LENGTH:
            p.add(f"{where}[{index}]", f"must be at most {MAX_TEST_PATH_LENGTH} characters")
        else:
            found.append(item)
    return tuple(found)


def _review(p: _Problems, table: Mapping[str, Any], location: str) -> ReviewSettings:
    """The project's [review] table. The preset is a name of the kit's templates/tiers/*.toml,
    checked against the kit where the server has it (reviews.kit.presets)."""
    if "review" not in table:
        return ReviewSettings()
    where = f"{location}.review"
    body = _table(p, table["review"], where)
    if body is None:
        return ReviewSettings()
    _check_keys(p, body, where, REVIEW_KEYS)
    preset = body.get("preset", "default")
    if not isinstance(preset, str) or not PRESET_PATTERN.fullmatch(preset):
        p.add(f"{where}.preset", "must be the name of one of the kit's tier presets")
        preset = "default"
    return ReviewSettings(
        preset=preset,
        auto=_get_bool(p, body, where, "auto", False),
        comment=_get_bool(p, body, where, "comment", False),
    )


def _run_comments(p: _Problems, table: Mapping[str, Any], location: str) -> RunCommentSettings:
    """The project's [run_comments] table (runs/comment.py)."""
    if "run_comments" not in table:
        return RunCommentSettings()
    where = f"{location}.run_comments"
    body = _table(p, table["run_comments"], where)
    if body is None:
        return RunCommentSettings()
    _check_keys(p, body, where, RUN_COMMENT_KEYS)
    owners = _str_list(
        p,
        body,
        where,
        "inline_images",
        pattern=OWNER_OR_ALL_PATTERN,
        what='a GitHub account name or "*"',
    )
    return RunCommentSettings(
        post=_get_bool(p, body, where, "post", False),
        inline_images=tuple(owner.lower() for owner in owners),
    )


def _status_comments(
    p: _Problems, table: Mapping[str, Any], location: str
) -> StatusCommentSettings:
    """The project's [status_comments] table (publicruns)."""
    if "status_comments" not in table:
        return StatusCommentSettings()
    where = f"{location}.status_comments"
    body = _table(p, table["status_comments"], where)
    if body is None:
        return StatusCommentSettings()
    _check_keys(p, body, where, STATUS_COMMENT_KEYS)
    return StatusCommentSettings(
        post=_get_bool(p, body, where, "post", False),
        report=_get_bool(p, body, where, "report", False),
    )


def _project(p: _Problems, key: str, raw: object, connection_names: set[str]) -> Project | None:
    location = f"projects.{key}"
    if not KEY_PATTERN.fullmatch(key):
        p.add(location, "the key must be lowercase letters, digits and hyphens")
    table = _table(p, raw, location)
    if table is None:
        return None
    before = len(p)
    _check_keys(p, table, location, PROJECT_KEYS)
    name = _get_str(p, table, location, "name")
    root = _get_str(p, table, location, "root")
    if root and not REPO_PATTERN.fullmatch(root):
        p.add(f"{location}.root", 'must look like "owner/name"')
        root = ""
    base_branch = _get_str(p, table, location, "base_branch")
    discover = _get_str(p, table, location, "discover")
    if discover and discover not in DISCOVER_MODES:
        p.add(f"{location}.discover", f"must be one of: {', '.join(DISCOVER_MODES)}")
    access = _access(p, table, location, root)
    extra_repos = _repo_list(p, table, location, "extra_repos")
    forks = _get_bool(p, table, location, "forks", True)
    test_paths = _test_paths(p, table, location)
    review = _review(p, table, location)
    run_comments = _run_comments(p, table, location)
    status_comments = _status_comments(p, table, location)
    strategies: list[Strategy] = []
    raw_strategies = table.get("strategies", {})
    strategies_at = f"{location}.strategies"
    if isinstance(raw_strategies, dict):
        for strategy_key, body in raw_strategies.items():
            strategy = _strategy(p, key, strategy_key, body, connection_names)
            if strategy is not None:
                strategies.append(strategy)
    else:
        p.add(strategies_at, "must be a table of strategies")
    if len(p) > before:
        return None
    return Project(
        key,
        name,
        access,
        root,
        base_branch,
        discover,
        extra_repos,
        forks,
        tuple(strategies),
        test_paths,
        review,
        run_comments,
        status_comments,
    )


# ---------------------------------------------------------------- strategies


def _input_table(p: _Problems, raw: object, location: str) -> dict[str, str]:
    table = _table(p, raw, location)
    found: dict[str, str] = {}
    for name, template in (table or {}).items():
        if not INPUT_PATTERN.fullmatch(name):
            p.add(
                f"{location}.{name}", "an input name is lowercase letters, digits and underscores"
            )
        elif not isinstance(template, str):
            p.add(f"{location}.{name}", "must be a string")
        else:
            for problem in templates.check(template):
                p.add(f"{location}.{name}", problem)
            found[name] = template
    return found


def _no_max_active(driver: drivers.Driver) -> str:
    """Why a runner that runs something has no `max_active`: its driver's runs are queued by the
    machines that run them, or run on this computer, which runs one test at a time."""
    if getattr(driver, "runs_here", False):
        return (
            "not a setting: this computer runs one test at a time, counted across every project "
            "and strategy"
        )
    return (
        f"not a setting: {driver.label} queues its runs itself, so the app does not limit how "
        "many run at once"
    )


def _runner(
    p: _Problems,
    location: str,
    key: str,
    table: Mapping[str, Any],
    connection_names: set[str],
    *,
    shorthand: bool = False,
) -> Runner | None:
    """One runner, from a `runners.<key>` table, or with `shorthand` from the strategy's own
    table (whose label is then the strategy's: the runner is called what its driver calls it)."""
    before = len(p)
    driver_key = _get_str(p, table, location, "driver")
    driver = None
    if driver_key and driver_key not in drivers.driver_keys():
        known = drivers.driver_keys()
        p.add(f"{location}.driver", f'unknown driver "{driver_key}"{_suggest(driver_key, known)}')
    elif driver_key:
        driver = drivers.get_driver(driver_key)
    if driver is None:
        return None

    # Keys the driver adds are known only once its key is
    own_keys = RUNNER_KEYS | STRATEGY_KEYS if shorthand else RUNNER_KEYS
    _check_keys(p, table, location, own_keys | set(driver.config_keys))
    for name, required in driver.config_keys.items():
        if required and name not in table:
            p.add(location, f'missing "{name}" (needed by the "{driver_key}" driver)')
    options = {k: v for k, v in table.items() if k in driver.config_keys}

    connection = None
    if "connection" in table:
        connection = _get_str(p, table, location, "connection")
        if connection and connection not in connection_names:
            known = sorted(connection_names)
            p.add(
                f"{location}.connection",
                f'unknown connection "{connection}"{_suggest(connection, known)}',
            )
    elif driver.needs_connection:
        p.add(location, f'missing "connection" (needed by the "{driver_key}" driver)')

    typical: tuple[int, int] | None = None
    max_per_user = 0
    limit_hours = DEFAULT_LIMIT_HOURS
    if driver.executes:
        minutes = table.get("typical_minutes")
        typical = (1, 1)
        if minutes is None:
            p.add(location, 'missing "typical_minutes"')
        elif (
            not isinstance(minutes, list)
            or len(minutes) != 2
            or not all(_is_int(m) for m in minutes)
            or not 1 <= minutes[0] <= minutes[1]
        ):
            p.add(
                f"{location}.typical_minutes", "must be [least, most] in whole minutes, least first"
            )
        else:
            typical = (minutes[0], minutes[1])
        if "max_active" in table:
            p.add(f"{location}.max_active", _no_max_active(driver))
        max_per_user = _get_int(p, table, location, "max_per_user")
        limit_hours = _get_int(
            p,
            table,
            location,
            "limit_hours",
            maximum=MAX_LIMIT_HOURS,
            default=DEFAULT_LIMIT_HOURS,
        )
    else:
        for name in sorted(EXECUTING_KEYS & set(table)):
            p.add(
                f"{location}.{name}",
                f'the "{driver_key}" driver starts nothing, so it has no {name}',
            )

    label = driver.label if shorthand else table.get("label", driver.label)
    if not isinstance(label, str) or not label.strip():
        p.add(f"{location}.label", "must be a non-empty string")
        label = driver.label
    runner = Runner(
        key=key,
        label=label,
        driver=driver_key,
        runs_on=_get_str(p, table, location, "runs_on", required=driver.executes),
        help=_get_str(p, table, location, "help", required=False) if not shorthand else "",
        typical_minutes=typical,
        max_per_user=max_per_user,
        limit_hours=limit_hours,
        connection=connection,
        can_read_private=_repo_list(p, table, location, "can_read_private"),
        options=MappingProxyType(options),
    )
    return None if len(p) > before else runner


def _runners(
    p: _Problems, table: Mapping[str, Any], location: str, connection_names: set[str]
) -> tuple[Runner, ...]:
    """The strategy's runners: its `runners` tables, or the one its own table describes."""
    shorthand = (RUNNER_KEYS - STRATEGY_KEYS) & set(table)
    if "runners" in table:
        for name in sorted(shorthand):
            p.add(
                f"{location}.{name}",
                NO_MAX_ACTIVE
                if name == "max_active"
                else 'belongs to a runner: with "runners", each runner has its own',
            )
        raw = _table(p, table["runners"], f"{location}.runners") or {}
        if not raw:
            p.add(f"{location}.runners", "no runner is defined")
        found = []
        for key, body in raw.items():
            where = f"{location}.runners.{key}"
            if not KEY_PATTERN.fullmatch(key):
                p.add(where, "the key must be lowercase letters, digits and hyphens")
            runner_table = _table(p, body, where)
            if runner_table is not None:
                runner = _runner(p, where, key, runner_table, connection_names)
                if runner is not None:
                    found.append(runner)
        return tuple(found)
    if "driver" not in table:
        p.add(location, 'missing "runners" (or, for one way to run, "driver")')
        return ()
    runner = _runner(p, location, SHORTHAND_RUNNER_KEY, table, connection_names, shorthand=True)
    return () if runner is None else (runner,)


def _strategy(
    p: _Problems, project_key: str, key: str, raw: object, connection_names: set[str]
) -> Strategy | None:
    location = f"projects.{project_key}.strategies.{key}"
    if not KEY_PATTERN.fullmatch(key):
        p.add(location, "the key must be lowercase letters, digits and hyphens")
    table = _table(p, raw, location)
    if table is None:
        return None
    before = len(p)

    runners = _runners(p, table, location, connection_names)
    if "runners" in table:
        _check_keys(p, table, location, STRATEGY_KEYS | RUNNER_KEYS)
    result_key = _get_str(p, table, location, "result")
    if result_key and result_key not in adapters.adapter_keys():
        known = adapters.adapter_keys()
        p.add(f"{location}.result", f'unknown adapter "{result_key}"{_suggest(result_key, known)}')

    pr_inputs: dict[str, dict[str, str]] = {}
    if "pr_inputs" in table:
        roles = _table(p, table["pr_inputs"], f"{location}.pr_inputs") or {}
        for role, inputs in roles.items():
            where = f"{location}.pr_inputs.{role}"
            if role not in ROLES:
                p.add(where, f'unknown role "{role}", use one of: {", ".join(ROLES)}')
                continue
            pr_inputs[role] = _input_table(p, inputs, where)
    fixed_inputs: dict[str, str] = {}
    if "fixed_inputs" in table:
        fixed_inputs = _input_table(p, table["fixed_inputs"], f"{location}.fixed_inputs")

    for name in {n for inputs in pr_inputs.values() for n in inputs} & set(fixed_inputs):
        p.add(location, f'input "{name}" is in both pr_inputs and fixed_inputs')
    # input -> the roles whose pull requests set it. A form field must never share an input
    # with one of these (for fixed inputs: every role), or a person's value could override it.
    set_for_roles: dict[str, set[str]] = {name: set(ROLES) for name in fixed_inputs}
    for role, inputs in pr_inputs.items():
        for name in inputs:
            set_for_roles.setdefault(name, set()).add(role)

    fields = _fields(p, table.get("fields", []), f"{location}.fields", set_for_roles)
    autofill = _autofill(p, table, location)

    strategy = Strategy(
        project_key=project_key,
        key=key,
        label=_get_str(p, table, location, "label"),
        summary=_get_str(p, table, location, "summary"),
        result=result_key,
        only_repos=_repo_list(p, table, location, "only_repos"),
        only_roles=_str_list(p, table, location, "only_roles", choices=ROLES),
        pr_inputs=MappingProxyType({r: MappingProxyType(i) for r, i in pr_inputs.items()}),
        fixed_inputs=MappingProxyType(fixed_inputs),
        fields=fields,
        runners=runners,
        autofill=autofill,
    )
    if len(p) > before:
        return None
    for runner in runners:
        where = f"{location}.runners.{runner.key}" if "runners" in table else location
        try:
            drivers.get_driver(runner.driver).validate(strategy, runner)
        except ValueError as error:
            p.add(where, str(error))
    return None if len(p) > before else strategy


def _autofill(p: _Problems, table: Mapping[str, Any], location: str) -> AutofillSetup | None:
    """The strategy's `autofill` table: a facts file inside the config folder, which must exist."""
    if "autofill" not in table:
        return None
    where = f"{location}.autofill"
    body = _table(p, table["autofill"], where)
    if body is None:
        return None
    _check_keys(p, body, where, AUTOFILL_KEYS)
    facts = _get_str(p, body, where, "facts")
    if not facts:
        return None
    relative = PurePosixPath(facts)
    root = config_dir().resolve()
    inside = (root / relative).resolve()
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or relative.suffix != ".md"
        or not inside.is_relative_to(root)
    ):
        p.add(f"{where}.facts", "must be a .md file in webapp/config/, written relative to it")
        return None
    if not inside.is_file():
        p.add(f"{where}.facts", f"there is no file webapp/config/{facts}")
        return None
    return AutofillSetup(facts=facts, rail_button=_get_bool(p, body, where, "rail_button", False))


# ---------------------------------------------------------------- fields


def _fields(
    p: _Problems, raw: object, location: str, set_for_roles: Mapping[str, set[str]]
) -> tuple[Field, ...]:
    if not isinstance(raw, list):
        p.add(location, "must be an array of tables, written [[...fields]]")
        return ()
    parsed: list[tuple[str, dict[str, Any], Any]] = []
    for index, item in enumerate(raw):
        where = f"{location}[{index}]"
        table = _table(p, item, where)
        if table is not None:
            parsed.append((where, *_field_parts(p, table, where)))
    # Pass two needs every field, so the cross-checks wait for the whole list
    by_input: dict[str, dict[str, Any]] = {}
    for where, kwargs, _show in parsed:
        name = kwargs.get("input", "")
        if not name:
            continue
        if name in by_input:
            p.add(f"{where}.input", f'duplicate field input "{name}"')
        elif (
            name in set_for_roles
            and (set(kwargs["only_roles"]) or set(ROLES)) & set_for_roles[name]
        ):
            p.add(
                f"{where}.input",
                f'"{name}" is also set by pr_inputs or fixed_inputs, which a form field '
                "must not be able to override",
            )
        by_input.setdefault(name, kwargs)
    built = []
    for where, kwargs, show in parsed:
        kwargs["show_if"] = _show_if(p, show, f"{where}.show_if", kwargs["input"], by_input)
        built.append(Field(**kwargs))
    return tuple(built)


def _field_parts(p: _Problems, table: dict[str, Any], where: str):
    """Everything about one field that does not depend on the others, and its raw show_if."""
    kind = _get_str(p, table, where, "type")
    if kind and kind not in FIELD_TYPES:
        p.add(f"{where}.type", f"must be one of: {', '.join(FIELD_TYPES)}")
        kind = ""
    allowed = set(FIELD_KEYS)
    if kind:
        allowed |= FIELD_TYPE_KEYS[kind]
    for name in table:
        if name in allowed:
            continue
        if any(name in keys for keys in FIELD_TYPE_KEYS.values()):
            p.add(where, f'"{name}" does not apply to a field of type "{kind or "?"}"')
        else:
            p.add(where, f'unknown key "{name}"{_suggest(name, allowed)}')

    name = _get_str(p, table, where, "input")
    if name and not INPUT_PATTERN.fullmatch(name):
        p.add(f"{where}.input", "an input name is lowercase letters, digits and underscores")
        name = ""
    kwargs: dict[str, Any] = {
        "input": name,
        "label": _get_str(p, table, where, "label"),
        "type": kind,
        "required": _get_bool(p, table, where, "required", False),
        "only_repos": _repo_list(p, table, where, "only_repos"),
        "only_roles": _str_list(p, table, where, "only_roles", choices=ROLES),
    }
    help_text = table.get("help", "")
    if not isinstance(help_text, str):
        p.add(f"{where}.help", "must be a string")
        help_text = ""
    kwargs["help"] = help_text

    default = table.get("default")
    at = f"{where}.default"
    if kind == "text":
        kwargs["max_length"] = _get_int(p, table, where, "max_length")
        if default is not None and (
            not isinstance(default, str) or len(default) > kwargs["max_length"]
        ):
            p.add(at, "must be text no longer than max_length")
            default = None
    elif kind == "number":
        for bound in ("min", "max"):
            if bound in table and not _is_number(table[bound]):
                p.add(f"{where}.{bound}", "must be a number")
            elif bound in table:
                kwargs[bound] = table[bound]
        low, high = kwargs.get("min"), kwargs.get("max")
        if low is not None and high is not None and low > high:
            p.add(where, "min is larger than max")
        if default is not None and (
            not _is_number(default)
            or (low is not None and default < low)
            or (high is not None and default > high)
        ):
            p.add(at, "must be a number between min and max")
            default = None
    elif kind == "bool":
        if default is not None and not isinstance(default, bool):
            p.add(at, "must be true or false")
            default = None
    elif kind == "branch":
        if default is not None and not (
            isinstance(default, str) and BRANCH_PATTERN.fullmatch(default)
        ):
            p.add(at, "must be a branch name: letters, digits, . _ / - and at most 100 characters")
            default = None
    elif kind == "choice":
        choices = _choices(p, table.get("choices"), f"{where}.choices")
        kwargs["choices"] = choices
        if default is not None and default not in {c.value for c in choices}:
            p.add(at, "must be one of the choices' values")
            default = None
    kwargs["default"] = default
    return kwargs, table.get("show_if")


def _choices(p: _Problems, raw: object, location: str) -> tuple[Choice, ...]:
    if raw is None:
        p.add(location.rsplit(".", 1)[0], 'missing "choices"')
        return ()
    if not isinstance(raw, list) or not raw:
        p.add(location, "must be a list with at least one choice")
        return ()
    found: list[Choice] = []
    for index, item in enumerate(raw):
        where = f"{location}[{index}]"
        table = _table(p, item, where)
        if table is None:
            continue
        _check_keys(p, table, where, CHOICE_KEYS)
        value = _get_str(p, table, where, "value")
        if value in {c.value for c in found}:
            p.add(f"{where}.value", f'duplicate value "{value}"')
        found.append(
            Choice(
                value,
                _get_str(p, table, where, "label"),
                _repo_list(p, table, where, "only_repos"),
                _str_list(p, table, where, "only_roles", choices=ROLES),
                _repo_list(p, table, where, "except_repos"),
                _str_list(p, table, where, "formerly"),
            )
        )
    taken = {c.value for c in found}
    for index, choice in enumerate(found):
        for old in choice.formerly:
            if old in taken:
                p.add(f"{location}[{index}].formerly", f'"{old}" is already another value')
            taken.add(old)
    return tuple(found)


def _show_if(p, raw, location, own_input, by_input) -> Mapping[str, tuple[Any, ...]]:
    if raw is None:
        return MappingProxyType({})
    table = _table(p, raw, location)
    if table is None:
        return MappingProxyType({})
    found: dict[str, tuple[Any, ...]] = {}
    for target, wanted in table.items():
        where = f"{location}.{target}"
        if target == own_input:
            p.add(location, f'a field cannot depend on itself ("{target}")')
            continue
        if target not in by_input:
            p.add(location, f'unknown field "{target}"{_suggest(target, by_input)}')
            continue
        values = tuple(wanted) if isinstance(wanted, list) else (wanted,)
        if not values or not all(isinstance(v, str | bool | int | float) for v in values):
            p.add(where, "must be a value, or a non-empty list of values")
            continue
        kind = by_input[target].get("type")
        if kind == "choice":
            valid = {c.value for c in by_input[target].get("choices", ())}
            for value in values:
                if value not in valid:
                    p.add(where, f'"{value}" is not one of the choices of "{target}"')
        elif kind == "bool" and not all(isinstance(v, bool) for v in values):
            p.add(where, f'"{target}" is true or false')
        found[target] = values
    return MappingProxyType(found)


# ---------------------------------------------------------------- the whole file


def _build(data: dict[str, Any], p: _Problems) -> Registry | None:
    _check_keys(p, data, "", TOP_KEYS, noun="table")
    connections = _connections(p, data.get("connections", {}))
    # the bot App that comments is looked up per repository, so no strategy may start runs with it
    connection_names = {c.name for c in connections if not c.comments}
    projects: list[Project] = []
    raw_projects = _table(p, data.get("projects", {}), "projects")
    for key, body in (raw_projects or {}).items():
        project = _project(p, key, body, connection_names)
        if project is not None:
            projects.append(project)
    if raw_projects is not None and not raw_projects:
        p.add("projects", "no project is defined")
    return None if p.items else Registry(connections, tuple(projects))


def load_text(text: str, source: str = "projects.toml") -> Registry:
    """Parse and validate config text. `source` names the file in error messages."""
    problems = _Problems()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ImproperlyConfigured(f"{source}: {error}") from error
    registry = _build(data, problems)
    if registry is None:
        raise ImproperlyConfigured(
            "\n".join(
                f"{source}: {location}: {message}" if location else f"{source}: {message}"
                for location, message in problems.items
            )
        )
    return registry


def load_path(path: Path | str) -> Registry:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ImproperlyConfigured(
            f"{display_path(path)}: cannot read the file ({error})"
        ) from error
    return load_text(text, display_path(path))
