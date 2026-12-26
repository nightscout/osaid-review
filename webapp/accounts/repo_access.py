"""Which repositories the person behind a request may see. Everything that shows a repository,
or anything of one (a pull request, a test run, an autofill, a review, a project whose root it
is), asks here, and a repository the person cannot read on GitHub is left out as if it did not
exist: from lists, counts, searches, pages (a 404), the API and the MCP tools.

The rule is GitHub's own: a public repository is seen by everyone; a private one only by people
GitHub says can read it. Nobody is exempt, staff and administrators included: the admin shows
them only what they could read on GitHub too (osaid_review.adminsite).

How a repository is known to be public, without asking GitHub (a gateway's `visibility`, and
the saved row): App A reads a repository it is not installed on with a token that reads public
repositories only, so such a repository is public; one it is installed on is what its
installation listed at the last housekeeping run (housekeeping.state.repo_privacy), or what the
last read of the repository itself said (a resolved `Repository` row). Anything else counts as
private until the person's access says otherwise, and so does a row GitHub would not let the
App read (`readable` false).

A private repository's readers are worked out ahead of time and saved
(accounts.repo_readers, housekeeping.models.RepoReader): for a person when they sign in, and for
everyone who has signed in on every housekeeping run. A page only reads those rows, once per
request, and never asks GitHub. A private repository with no saved answer for the person (one
found since their last check, say) is hidden until the next check.

Live-read local mode reads GitHub with the developer's own token: everything it reads, they can
read, so nothing is hidden there.

Background work (housekeeping, the sync, runs that report back) has no person and asks nothing
here: it sees everything, and only what it saves is then shown through this module.
"""

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace

from django.conf import settings
from django.http import HttpRequest

from github import GitHubError, get_gateway
from github.gateway import PUBLIC
from osaid_review import timing
from osaid_review.localmode import LIVE_READ
from registry import get_registry
from registry.model import Project, Registry, Strategy

_ATTRIBUTE = "_osaid_repo_access"


def _rule_repos(project: Project) -> list[str]:
    return [rule.repo or project.root for rule in project.access if not rule.team]


def _strategy_text(strategy: Strategy) -> str:
    """Everything about a strategy a person is shown, lower-cased: its words, its fixed inputs,
    its form's labels, help, defaults and choices, and its runners' words. (Not the repositories
    a runner can read, which the pages filter one by one, nor driver options, which are never
    shown.)"""
    parts = [strategy.label, strategy.summary, *map(str, strategy.fixed_inputs.values())]
    for field in strategy.fields:
        parts += [field.label, field.help, str(field.default or "")]
        parts += [choice.label for choice in field.choices]
    for runner in strategy.runners:
        parts += [runner.label, runner.runs_on, runner.help]
    return "\n".join(parts).lower()


class RepoAccess:
    """One request's view. Made once per request (`for_request`); every answer is kept on it, and
    the person's saved readers' answers are read once (one query), never from GitHub."""

    def __init__(self, request: HttpRequest | None) -> None:
        self.request = request
        user = getattr(request, "user", None)
        self.login = user.get_username() if user is not None and user.is_authenticated else ""
        self.everything = getattr(settings, "LOCAL_MODE", None) == LIVE_READ
        self._seen: dict[str, bool] = {}
        self._hidden: frozenset[str] | None = None
        self._hidden_projects: frozenset[str] | None = None
        self._hidden_strategies: frozenset[tuple[str, str]] | None = None
        self._hidden_ids: frozenset[int] | None = None
        self._readers: dict[str, bool] | None = None
        self._unchecked: set[str] = set()

    # ---- one repository

    def can_see(self, full_name: str) -> bool:
        """Whether the person may see the repository ("owner/name", any case, a former name
        too)."""
        if self.everything:
            return True
        if not full_name:
            return False
        key = full_name.lower()
        if key not in self._seen:
            self._seen[key] = self._decide(full_name, self._row(full_name))
        if key in self._unchecked:
            self._check_now(full_name)
        return self._seen[key]

    def _row(self, full_name: str):
        from pulls import repositories

        return repositories.named(full_name)

    def _decide(self, full_name: str, row) -> bool:
        name = row.full_name if row is not None else full_name
        if row is not None and not row.readable:
            # The app cannot read it, so it is not public (a public one it could): only its name
            # can be shown, and only to someone GitHub lets read it
            return self._can_read(name)
        if self._public(full_name, row):
            return True
        return self._can_read(name)

    @staticmethod
    def _public(full_name: str, row) -> bool:
        """Known to be public, from what is held here (no call to GitHub)."""
        if row is not None and row.private:
            return False
        try:
            said = get_gateway().visibility(row.full_name if row is not None else full_name)
        except (AttributeError, GitHubError):
            said = None
        if said == PUBLIC:
            return True
        if said is not None and said != "unknown":
            return False  # private, as the installation listed it
        return row is not None and row.resolved_at is not None and not row.private

    def _can_read(self, full_name: str) -> bool:
        """What the last check saved (accounts.repo_readers). No saved answer (a repository found
        since the person's last check) is a no, and is noted, so that a page of that one
        repository can check it on the spot (`_check_now`)."""
        if not self.login:
            return False
        if self._readers is None:
            from . import repo_readers

            self._readers = repo_readers.answers(self.login)
        key = full_name.lower()
        if key not in self._readers:
            self._unchecked.add(key)
            return False
        return self._readers[key]

    def _check_now(self, full_name: str) -> None:
        """Check one repository that has no saved answer for the person, and save it: one GitHub
        call, the first time they open a page of a repository found since their last check.
        Lists never do this; they leave such a repository out until the next check."""
        from . import access, repo_readers

        key = full_name.lower()
        self._unchecked.discard(key)
        try:
            own = not access.app_reads(get_gateway(), full_name)
            token = access.user_token(self.request, renew=own)
        except GitHubError:
            token = None
        allowed = repo_readers.check_one(self.login, full_name, token)
        if allowed is None:
            return  # GitHub could not say: still hidden, and asked again next time
        self._readers[key] = allowed
        self._seen[key] = allowed
        if allowed:  # the lists made before left it out: make them again
            self._hidden = self._hidden_ids = None
            self._hidden_projects = self._hidden_strategies = None

    # ---- everything at once

    def _known_names(self) -> dict[str, str]:
        return known_names()

    def hidden_names(self) -> frozenset[str]:
        """Every repository the app knows of that the person may not see, lower-cased (former
        names of a hidden repository included)."""
        if self.everything:
            return frozenset()
        if self._hidden is None:
            self._hidden, self._hidden_ids = self._find_hidden()
        return self._hidden

    @timing.timed("hidden_repos")
    def _find_hidden(self) -> tuple[frozenset[str], frozenset[int]]:
        """The hidden repositories' names and row ids."""
        from housekeeping import state
        from pulls.models import Repository, RepositoryName

        rows = {row.full_name.lower(): row for row in Repository.objects.all()}
        hidden: set[str] = set()
        with state.using(state.snapshot()):
            for key, name in self._known_names().items():
                if key not in self._seen:
                    self._seen[key] = self._decide(name, rows.get(key))
                if not self._seen[key]:
                    hidden.add(key)
        ids = {row.pk for key, row in rows.items() if key in hidden}
        for old, repo_id in RepositoryName.objects.values_list("name", "repository_id"):
            if repo_id in ids:
                hidden.add(old.lower())
        return frozenset(hidden), frozenset(ids)

    def hidden_repo_ids(self) -> frozenset[int]:
        """The primary keys of the hidden repositories' rows."""
        if self.everything:
            return frozenset()
        self.hidden_names()
        return self._hidden_ids or frozenset()

    def hidden_projects(self) -> frozenset[str]:
        """The keys of the projects the person may not see at all: one whose root, or a
        repository its access rules name, they may not see. Such a project is left out
        everywhere, its name included, since its page and its access reasons would name the
        repository."""
        if self.everything:
            return frozenset()
        if self._hidden_projects is None:
            hidden = self.hidden_names()
            self._hidden_projects = frozenset(
                p.key
                for p in get_registry().projects
                if p.root.lower() in hidden
                or any(name.lower() in hidden for name in _rule_repos(p))
            )
        return self._hidden_projects

    def project_hidden(self, key: str) -> bool:
        return key in self.hidden_projects()

    def members(self, members: Iterable) -> tuple:
        """The memberships (pulls.membership.Member) of projects the person may see."""
        hidden = self.hidden_projects()
        return tuple(m for m in members if m.project not in hidden)

    def hidden_strategies(self) -> frozenset[tuple[str, str]]:
        """The (project key, strategy key) of every strategy the person may not see: each of a
        hidden project, each whose words name a repository they may not see (one that builds a
        change into a private superproject, say), and each offered only for repositories they may
        not see. Such a strategy is not offered, listed or
        started, and its runs and autofills are left out like those of a hidden repository."""
        if self.everything:
            return frozenset()
        if self._hidden_strategies is None:
            names = self.hidden_names()
            hidden_projects = self.hidden_projects()
            pattern = (
                re.compile(
                    r"(?<![\w.-])("
                    + "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
                    + r")(?![\w.-])"
                )
                if names
                else None
            )
            self._hidden_strategies = frozenset(
                (project.key, strategy.key)
                for project in get_registry().projects
                for strategy in project.strategies
                if project.key in hidden_projects
                or (pattern is not None and pattern.search(_strategy_text(strategy)))
                or (
                    strategy.only_repos
                    and all(self.name_hidden(name) for name in strategy.only_repos)
                )
            )
        return self._hidden_strategies

    def strategy_hidden(self, project_key: str, strategy_key: str) -> bool:
        return (project_key, strategy_key) in self.hidden_strategies()

    def strategies(self, project: Project) -> tuple[Strategy, ...]:
        """The project's strategies the person may see."""
        hidden = self.hidden_strategies()
        return tuple(s for s in project.strategies if (project.key, s.key) not in hidden)

    def visible_projects(self) -> list[Project]:
        hidden = self.hidden_projects()
        return [p for p in get_registry().projects if p.key not in hidden]

    def registry(self):
        """The registry without the projects and strategies the person may not see, for code that
        offers projects by going through the registry (the tabs, the group forms, the strategies
        page). Never for code that saves anything, which must see every project."""
        registry = get_registry()
        if not self.hidden_projects() and not self.hidden_strategies():
            return registry
        projects = tuple(replace(p, strategies=self.strategies(p)) for p in self.visible_projects())
        return Registry(registry.connections, projects)

    def shown(self, names: Iterable[str]) -> list[str]:
        """The names the person may see, in the order given."""
        hidden = self.hidden_names()
        return [name for name in names if name.lower() not in hidden]

    def visible(
        self,
        queryset,
        *,
        repository: str = "",
        project: str = "",
        name: str = "",
        strategy: str = "",
    ):
        """The queryset without the rows of hidden repositories or projects: `repository` names
        the field (or path, "pull__repository") of the row's Repository, `project` a field holding
        a project key, `name` a field holding a repository's name ("owner/name", any case), and
        `strategy` (with `project`) a field holding a strategy key."""
        if self.everything:
            return queryset
        if repository:
            ids = self.hidden_repo_ids()
            if ids:
                queryset = queryset.exclude(**{f"{repository}__in": ids})
        if project:
            keys = self.hidden_projects()
            if keys:
                queryset = queryset.exclude(**{f"{project}__in": keys})
            if strategy:
                pairs = {(k, s) for k, s in self.hidden_strategies() if k not in keys}
                if pairs:
                    from django.db.models import Q

                    either = Q()
                    for project_key, strategy_key in sorted(pairs):
                        either |= Q(**{project: project_key, strategy: strategy_key})
                    queryset = queryset.exclude(either)
        if name:
            names = self.hidden_names()
            if names:
                from django.db.models.functions import Lower

                queryset = queryset.alias(_hidden_name=Lower(name)).exclude(_hidden_name__in=names)
        return queryset

    def name_hidden(self, full_name: str, *, check_unsaved: bool = False) -> bool:
        """Like `not can_see`, but answered from the whole list once it is made (a name the app
        does not know is asked about on its own). `check_unsaved` is for a page of that one
        repository: a private repository with no saved answer for the person is then checked on
        the spot, once (`_check_now`). Anything that goes through many names leaves it off, and
        such a repository stays hidden there until the next check."""
        if self.everything:
            return False
        if not full_name:
            return True
        hidden = self.hidden_names()
        key = full_name.lower()
        if check_unsaved and key in self._unchecked:
            self._check_now(full_name)
            return not self._seen[key]
        if key in hidden:
            return True
        if key in self._seen:
            return not self._seen[key]
        return not self.can_see(full_name)


def known_names() -> dict[str, str]:
    """Every repository name the app could show, lower-cased to as written: each saved row's,
    and each the registry names (roots, extra repositories, access rules' repositories,
    discovered ones)."""
    from pulls import discovery
    from pulls.models import Repository

    names: dict[str, str] = {}
    for name in Repository.objects.values_list("full_name", flat=True):
        names.setdefault(name.lower(), name)
    for project in get_registry().projects:
        for entry in discovery.project_repos(project):
            names.setdefault(entry.repo.lower(), entry.repo)
        for name in _rule_repos(project):
            names.setdefault(name.lower(), name)
    return names


def names_to_check() -> dict[str, str]:
    """`known_names` and every repository a project's strategies name, which pages can show
    too (the strategies page): the names accounts.repo_readers checks for each person."""
    names = known_names()
    for project in get_registry().projects:
        for name in _strategy_repos(project):
            names.setdefault(name.lower(), name)
    return names


def _strategy_repos(project: Project) -> Iterator[str]:
    """The repositories a project's strategies name: the ones they are only offered for, and
    the private ones their runners can read."""
    for strategy in project.strategies:
        yield from strategy.only_repos
        for runner in strategy.runners:
            yield from runner.can_read_private
        for field in strategy.fields:
            yield from field.only_repos
            for choice in field.choices:
                yield from (*choice.only_repos, *choice.except_repos)


def needs_a_reader_check(full_name: str, row) -> bool:
    """Whether who may see the repository depends on who can read it on GitHub: it is not known
    to be public, or the App cannot read it (`RepoAccess._decide`)."""
    if row is not None and not row.readable:
        return True
    return not RepoAccess._public(full_name, row)


class _Nobody(RepoAccess):
    """Work no person asked for (housekeeping, the sync, a run reporting back): sees
    everything."""

    def __init__(self) -> None:
        super().__init__(None)
        self.everything = True


NOBODY = _Nobody()


# The view of the request being answered, for code that has no request at hand (pulls.lookup,
# the API's queries). Set for each request by accounts.middleware.RepoAccessMiddleware; threads
# a request starts do not inherit it, and nothing outside a request sets it, so background work
# sees everything (NOBODY).
_current: ContextVar[RepoAccess | None] = ContextVar("osaid_repo_access", default=None)


def current() -> RepoAccess:
    """The view of the request being answered, or NOBODY outside one."""
    return _current.get() or NOBODY


@contextmanager
def viewing(request: HttpRequest | None) -> Iterator[RepoAccess]:
    """Answer everything inside as the person behind `request` would see it."""
    viewer = for_request(request)
    token = _current.set(viewer)
    try:
        yield viewer
    finally:
        _current.reset(token)


def for_request(request: HttpRequest | None) -> RepoAccess:
    """The request's view, made on first use and kept on the request. None (no request: work
    nobody asked for) sees everything."""
    if request is None:
        return NOBODY
    held = getattr(request, _ATTRIBUTE, None)
    if held is None:
        held = RepoAccess(request)
        with suppress(AttributeError):
            setattr(request, _ATTRIBUTE, held)
    return held
