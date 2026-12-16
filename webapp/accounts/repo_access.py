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

A private repository is asked about once per person (`Gateway.repo_permission`, at least read),
and the answer kept in the session, or on the API token's row for a token request, for
settings.ACCESS_RECHECK_SECONDS, like the access check's own answers. Never in the shared cache,
which anything that can reach it could write (osaid_review/caching.py). An answer GitHub could
not give is a no, and is not kept, so the next request asks again.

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
from github.gateway import PUBLIC, at_least
from osaid_review.localmode import LIVE_READ
from registry import get_registry
from registry.model import Project, Registry, Strategy

SESSION_KEY = "repo_access"
_ATTRIBUTE = "_osaid_repo_access"


def now() -> float:
    """The clock the kept answers go by: the access check's own, so both age together."""
    from . import access

    return access.now()


class _TokenStore:
    """A token request keeps its answers on the token's row (ApiToken.repo_access)."""

    def __init__(self, token) -> None:
        self.token = token

    def get(self, key, default=None):
        return self.token.repo_access or default

    def __setitem__(self, key, value) -> None:
        self.token.repo_access = value
        type(self.token).objects.filter(pk=self.token.pk).update(repo_access=value)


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
    """One request's view. Made once per request (`for_request`); every answer is kept on it, so
    a page that asks about the same repository many times asks GitHub at most once."""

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
        self._stored: dict | None = None
        self._dirty = False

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
            self._save()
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
        if not self.login:
            return False
        key = full_name.lower()
        kept = self._kept().get(key)
        if kept is not None:
            return kept
        from . import access

        try:
            token = access.user_token(self.request)
            level = get_gateway().repo_permission(full_name, self.login, token)
        except GitHubError:
            return False  # fail closed, and ask again next time
        allowed = at_least(level, "read")
        self._keep(key, allowed)
        return allowed

    # ---- the kept answers

    def _store(self):
        token = getattr(self.request, "api_token", None)
        if token is not None:
            return _TokenStore(token)
        return getattr(self.request, "session", None)

    def _kept(self) -> dict[str, bool]:
        if self._stored is None:
            self._stored = {}
            store = self._store()
            data = store.get(SESSION_KEY) if store is not None else None
            if isinstance(data, dict) and data.get("login") == self.login:
                fresh = now() - settings.ACCESS_RECHECK_SECONDS
                for name, value in (data.get("repos") or {}).items():
                    try:
                        allowed, checked = bool(value[0]), float(value[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    if fresh <= checked <= now():
                        self._stored[name] = (allowed, checked)
        return {name: value[0] for name, value in self._stored.items()}

    def _keep(self, key: str, allowed: bool) -> None:
        self._kept()
        self._stored[key] = (allowed, now())
        self._dirty = True

    def _save(self) -> None:
        if not self._dirty:
            return
        store = self._store()
        if store is None:
            return
        store[SESSION_KEY] = {
            "login": self.login,
            "repos": {name: [kept, at] for name, (kept, at) in self._stored.items()},
        }
        self._dirty = False

    # ---- everything at once

    def _known_names(self) -> dict[str, str]:
        """Every repository name the app could show: each saved row's, and each the registry
        names (roots, extra repositories, access rules' repositories, discovered ones)."""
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

    def hidden_names(self) -> frozenset[str]:
        """Every repository the app knows of that the person may not see, lower-cased (former
        names of a hidden repository included)."""
        if self.everything:
            return frozenset()
        if self._hidden is None:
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
            self._save()
            ids = {row.pk for key, row in rows.items() if key in hidden}
            for old, repo_id in RepositoryName.objects.values_list("name", "repository_id"):
                if repo_id in ids:
                    hidden.add(old.lower())
            self._hidden = frozenset(hidden)
            self._hidden_ids = frozenset(ids)
        return self._hidden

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

    def name_hidden(self, full_name: str) -> bool:
        """Like `not can_see`, but answered from the whole list once it is made (a name the app
        does not know is asked about on its own)."""
        if self.everything:
            return False
        if not full_name:
            return True
        hidden = self.hidden_names()
        key = full_name.lower()
        if key in hidden:
            return True
        if key in self._seen:
            return not self._seen[key]
        return not self.can_see(full_name)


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
