"""The configuration as immutable objects. Nothing here reads a file or touches the network."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

ROLES = ("root", "other")
PERMISSIONS = ("write", "triage", "maintain", "admin")
# "gitmodules": also the github.com repositories in root's .gitmodules. "org": also every other
# repository of root's owner (an organisation or a user), archived ones left out. "none": only
# root and extra_repos. The first two are found by housekeeping (pulls.discovery.refresh).
DISCOVER_MODES = ("gitmodules", "org", "none")
DISCOVERING_MODES = ("gitmodules", "org")
FIELD_TYPES = ("text", "choice", "bool", "number", "branch")

KEY_PATTERN = re.compile(r"[a-z][a-z0-9-]*")
INPUT_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
REPO_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# A branch name a person types. ASCII only: it ends up as an input to a build machine.
# The plan's ^[\w./-]{1,100}$, plus: no leading "-" (it would read as an option to git) and no ".."
BRANCH_PATTERN = re.compile(r"(?!.*\.\.)[\w.][\w./-]{0,99}", re.ASCII)

EMPTY: Mapping[str, Any] = MappingProxyType({})

# Which files the Files changed page treats as tests, for a project that says nothing. Each is
# matched against the whole path, case-sensitively, and `*` also crosses folders; so a rule for
# a file name comes twice, once for the top folder and once for any folder below it.
DEFAULT_TEST_PATHS: tuple[str, ...] = (
    "tests/*",
    "*/tests/*",
    "test/*",
    "*/test/*",
    "__tests__/*",
    "*/__tests__/*",
    "*Tests/*",
    "*Tests.swift",
    "*Test.swift",
    "test_*.py",
    "*/test_*.py",
    "*_test.py",
    "*_test.go",
    "*.spec.[jt]s",
    "*.spec.[jt]sx",
    "*.test.[jt]s",
    "*.test.[jt]sx",
)
MAX_TEST_PATHS = 50
MAX_TEST_PATH_LENGTH = 200


def same_repo(a: str, b: str) -> bool:
    """Owner and repository names compare without regard to case."""
    return a.lower() == b.lower()


def _listed(repo: str, repos: Iterable[str]) -> bool:
    return any(same_repo(repo, other) for other in repos)


def _applies(
    only_repos: tuple[str, ...], only_roles: tuple[str, ...], repo: str, role: str
) -> bool:
    if only_repos and not _listed(repo, only_repos):
        return False
    return not (only_roles and role not in only_roles)


@dataclass(frozen=True)
class Connection:
    """A GitHub App registered by name. `default` is App A, which signs people in and reads.
    `comments` is the bot App that posts on pull requests (github/commenter.py) and changes who
    they are assigned to (github/assigner.py): installed in
    several places and looked up per repository, like App A, and never a strategy's connection."""

    name: str
    default: bool = False
    description: str = ""
    comments: bool = False


@dataclass(frozen=True)
class AccessRule:
    """Either membership of a team, or a permission level on a repository (the project's root
    unless the rule names another). Exactly one of `team` and `permission` is set."""

    team: str | None = None
    permission: str | None = None
    repo: str | None = None

    @property
    def kind(self) -> str:
        return "team" if self.team else "permission"


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    only_repos: tuple[str, ...] = ()
    only_roles: tuple[str, ...] = ()
    except_repos: tuple[str, ...] = ()  # repositories it is not offered for
    formerly: tuple[str, ...] = ()  # values it replaces, still read as this one

    def applies_to(self, repo: str, role: str) -> bool:
        return _applies(self.only_repos, self.only_roles, repo, role) and not _listed(
            repo, self.except_repos
        )


@dataclass(frozen=True)
class Field:
    input: str
    label: str
    type: str
    help: str = ""
    default: str | bool | int | float | None = None
    required: bool = False
    # field input -> the values of that field at which this one is shown
    show_if: Mapping[str, tuple[Any, ...]] = EMPTY
    only_repos: tuple[str, ...] = ()
    only_roles: tuple[str, ...] = ()
    max_length: int | None = None  # text
    min: int | float | None = None  # number
    max: int | float | None = None  # number
    choices: tuple[Choice, ...] = ()  # choice

    def applies_to(self, repo: str, role: str) -> bool:
        return _applies(self.only_repos, self.only_roles, repo, role)

    def visible_choices(self, repo: str, role: str) -> tuple[Choice, ...]:
        return tuple(c for c in self.choices if c.applies_to(repo, role))

    def default_for(self, repo: str, role: str) -> str | bool | int | float | None:
        """The default as a repository sees it: the declared one, except for a choice whose
        declared default is not offered there, where it is the first choice that is."""
        if self.type != "choice":
            return self.default
        offered = self.visible_choices(repo, role)
        if not offered or any(c.value == self.default for c in offered):
            return self.default
        return offered[0].value


DEFAULT_LIMIT_HOURS = 24
MAX_LIMIT_HOURS = 168  # a week


def window_words(hours: int) -> str:
    """How long a personal limit lasts, to follow a number: "per day", "every 6 hours"."""
    if hours == 24:
        return "per day"
    return "every hour" if hours == 1 else f"every {hours} hours"


@dataclass(frozen=True)
class Runner:
    """One way to run a strategy's test: a driver and its settings, with what a person is told
    about it (where it runs, how long it takes) and how many runs one person may start with it in
    any `limit_hours` hours. How many run at once is not the runner's to say (runs/limits.py). A
    runner whose driver runs nothing itself (one that hands the person a command) has no minutes
    and no limits."""

    key: str
    label: str  # "GitHub Actions", "This computer", "Command to copy"
    driver: str
    runs_on: str = ""
    help: str = ""  # anything more a person should know before using it
    typical_minutes: tuple[int, int] | None = None
    max_per_user: int = 0
    limit_hours: int = 24
    connection: str | None = None
    can_read_private: tuple[str, ...] = ()
    # The keys only the driver understands, as written in the file
    options: Mapping[str, Any] = EMPTY

    def reads_private(self, repo: str) -> bool:
        return _listed(repo, self.can_read_private)

    @property
    def per_window(self) -> str:
        """The window of the personal limit in words: "per day", "every 6 hours", "every hour"."""
        return window_words(self.limit_hours)


@dataclass(frozen=True)
class AutofillSetup:
    """A strategy's autofill: an agent that reads the pull request and fills in the form for the
    person to check. `facts` is a Markdown file of what the agent cannot learn from the pull
    request (where things are in the app, what the test machines can do, what each choice
    means), relative to the config folder. With `rail_button`, the button the side rail has for
    this test while a pull request has none starts an autofill; without, it opens the empty form."""

    facts: str
    rail_button: bool = False


@dataclass(frozen=True)
class Strategy:
    """A test: what it is, which pull requests it applies to, the inputs it takes and how its
    result is read. How it is run is its runners' business: one or more, in the order the page
    offers them."""

    project_key: str
    key: str
    label: str
    summary: str
    result: str
    only_repos: tuple[str, ...] = ()
    only_roles: tuple[str, ...] = ()
    # role -> input -> template
    pr_inputs: Mapping[str, Mapping[str, str]] = EMPTY
    fixed_inputs: Mapping[str, str] = EMPTY
    fields: tuple[Field, ...] = ()
    runners: tuple[Runner, ...] = ()
    autofill: AutofillSetup | None = None

    def runner(self, key: str) -> Runner:
        for candidate in self.runners:
            if candidate.key == key:
                return candidate
        raise KeyError(key)

    def applies_to(self, repo: str, role: str) -> bool:
        return _applies(self.only_repos, self.only_roles, repo, role)

    def input_names(self) -> frozenset[str]:
        """Every input the strategy declares: form fields, pull-request inputs, fixed inputs."""
        names = {f.input for f in self.fields} | set(self.fixed_inputs)
        for inputs in self.pr_inputs.values():
            names |= set(inputs)
        return frozenset(names)

    def field(self, name: str) -> Field:
        for candidate in self.fields:
            if candidate.input == name:
                return candidate
        raise KeyError(name)


@dataclass(frozen=True)
class ReviewSettings:
    """A project's agentic review (reviews/, docs/agentic-review.md): the os-aid-review-kit tier
    preset its files are tiered by, whether a review starts by itself for a pull request whose
    changes touch high-tier files, and whether a person asking for one may also have the app post
    it on the pull request. Without a [projects.<key>.review] table: the kit's default preset,
    no auto-run and no comments."""

    preset: str = "default"
    auto: bool = False
    comment: bool = False


@dataclass(frozen=True)
class RunCommentSettings:
    """Posting a finished test run's comment on its pull request (runs/comment.py), as the bot
    App. `post` offers the button. `inline_images` are the accounts whose pull requests get the
    comment's screenshots inline ("*": all of them). Where the tests upload them to a private
    repository, only its readers can see them, so a pull request elsewhere gets their captions
    and a link to the run instead. Without a [projects.<key>.run_comments] table: no button."""

    post: bool = False
    inline_images: tuple[str, ...] = ()


@dataclass(frozen=True)
class StatusCommentSettings:
    """The bot's comment on a pull request when a test or an agentic review ends
    (publicruns/autocomment.py). `post` has it comment. `report` puts a test's report and log on its
    public page too: only where the repository the test runs in is public, as they are then
    already. Without a [projects.<key>.status_comments] table: neither."""

    post: bool = False
    report: bool = False


@dataclass(frozen=True)
class Project:
    key: str
    name: str
    access: tuple[AccessRule, ...]
    root: str
    base_branch: str
    discover: str
    extra_repos: tuple[str, ...] = ()
    forks: bool = True
    strategies: tuple[Strategy, ...] = ()
    # fnmatch patterns for test files; empty means DEFAULT_TEST_PATHS
    test_paths: tuple[str, ...] = ()
    review: ReviewSettings = ReviewSettings()
    run_comments: RunCommentSettings = RunCommentSettings()
    status_comments: StatusCommentSettings = StatusCommentSettings()

    @property
    def test_patterns(self) -> tuple[str, ...]:
        return self.test_paths or DEFAULT_TEST_PATHS

    def role_of(self, repo: str, discovered: Iterable[str] = ()) -> str | None:
        """ "root" for the project's root, "other" for any other repository it lists (extra
        repositories, and `discovered` ones the caller found), None for a stranger."""
        if same_repo(repo, self.root):
            return "root"
        if _listed(repo, self.extra_repos) or _listed(repo, discovered):
            return "other"
        return None

    def strategy(self, key: str) -> Strategy:
        for candidate in self.strategies:
            if candidate.key == key:
                return candidate
        raise KeyError(key)


@dataclass(frozen=True)
class Registry:
    connections: tuple[Connection, ...]
    projects: tuple[Project, ...]
    _projects_by_key: Mapping[str, Project] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        index = MappingProxyType({p.key: p for p in self.projects})
        object.__setattr__(self, "_projects_by_key", index)

    @property
    def project_keys(self) -> tuple[str, ...]:
        return tuple(p.key for p in self.projects)

    def project(self, key: str) -> Project:
        return self._projects_by_key[key]

    def connection(self, name: str) -> Connection:
        for candidate in self.connections:
            if candidate.name == name:
                return candidate
        raise KeyError(name)

    @property
    def default_connection(self) -> Connection:
        return next(c for c in self.connections if c.default)

    @property
    def comment_connection(self) -> Connection | None:
        """The bot App that posts comments on pull requests, or None where there is none."""
        return next((c for c in self.connections if c.comments), None)

    def projects_for_repo(self, repo: str) -> tuple[Project, ...]:
        """Projects that list `repo` by name. Forks and discovered submodules are resolved
        by the caller, which knows them."""
        return tuple(p for p in self.projects if p.role_of(repo) is not None)

    def test_patterns_for_projects(self, keys: Iterable[str]) -> tuple[str, ...]:
        """The test-file patterns of the given projects, together (each project's own, or the
        built-in ones when it names none). With no project at all: the built-in ones."""
        found: dict[str, None] = {}
        for key in keys:
            if key in self._projects_by_key:
                found.update(dict.fromkeys(self._projects_by_key[key].test_patterns))
        return tuple(found) or DEFAULT_TEST_PATHS

    def test_patterns_for_repo(self, repo: str) -> tuple[str, ...]:
        """The patterns for a repository that projects list by name. For a fork or a discovered
        submodule, pass the project keys of its resolution to `test_patterns_for_projects`."""
        return self.test_patterns_for_projects(p.key for p in self.projects_for_repo(repo))
