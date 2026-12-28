"""Each person's tabs over the pull request lists: Your projects, All projects, one per project
and the groups they make themselves, in the order they choose, some shown and the rest hidden
behind the caret, with one the home page opens on.

Nobody has to arrange anything. Until someone changes their tabs they see Your projects (opened
first), then each project they are part of (`Decision.involved`: in one of its access teams or
with write access to its root), and everything else is hidden. Once they change something their
arrangement is kept (models.TabSettings), and a project added to the config later, or one they
become part of later, is put at the end of their shown tabs if they are part of it and hidden
otherwise.

Nothing here touches the database or GitHub: `resolve` turns what was saved, the registry and
what the person is part of into a Layout, and `Editor` turns a Layout and one change into what to
save. A saved arrangement is read defensively: tabs that no longer exist are dropped and anything
malformed is ignored, so an old or hand-edited row never breaks a page.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from registry.model import Registry

MINE = "mine"  # Your projects
ALL = "all"  # All projects
GROUP_PREFIX = "g:"  # a group's tab id is "g:<number>"; a project key cannot contain ":"
MINE_PATH = "/mine/"  # Your projects when it is not the tab the home page opens on
ALL_PATH = "/all/"
HOME_PATH = "/"
MAX_GROUPS = 20
MAX_GROUP_NAME = 40
MAX_GROUP_REPOS = 50
MAX_TAB_REPOS = 200  # how many repositories a tab's own choice may name
# What a tab's choice of repositories does with the ones it names (RepoRule): no choice is the
# tab's usual repositories
EXCLUDE = "exclude"  # the usual ones but these, so ones added later still appear
ONLY = "only"  # these and no others
# Only in Your projects, where no choice means "as the project's tab": the usual ones all the same
USUAL = "usual"
VERSION = 1


class TabChangeError(ValueError):
    """A change that cannot be made, in words the page can show."""


def project_path(key: str) -> str:
    return f"/p/{key}/"


def group_path(number: int) -> str:
    return f"/g/{number}/"


def group_id(number: int) -> str:
    return f"{GROUP_PREFIX}{number}"


@dataclass(frozen=True)
class Group:
    """A tab of the person's own: the pull requests of the projects they picked (every repository
    of each, as the project lists them now) and of the single repositories they picked
    ("owner/name", as offered when they picked them)."""

    number: int
    name: str
    projects: tuple[str, ...]
    repos: tuple[str, ...] = ()

    def has_repo(self, repo: str) -> bool:
        return repo.lower() in {r.lower() for r in self.repos}


@dataclass(frozen=True)
class Tab:
    id: str  # "mine", "all", a project key or "g:<number>"
    label: str
    own_path: str  # its address when it is not the one the home page opens on
    kind: str  # "builtin" | "project" | "group"
    group: Group | None = None


@dataclass(frozen=True)
class Layout:
    shown: tuple[Tab, ...]
    hidden: tuple[Tab, ...]
    default: Tab
    groups: tuple[Group, ...]
    # the project keys taken as those the person is part of when this was worked out (when that
    # cannot be known just now: what was known when they last saved, or every project)
    involved: frozenset[str] = frozenset()
    next_group: int = 1
    saved: bool = False  # whether the person has ever changed their tabs
    projects: tuple[tuple[str, str], ...] = ()  # (key, name) of every project, for group forms

    def path_of(self, tab: Tab) -> str:
        """The address a tab links to: the home page for the one it opens on."""
        return HOME_PATH if tab.id == self.default.id else tab.own_path

    def tab(self, tab_id: str) -> Tab | None:
        for tab in (*self.shown, *self.hidden):
            if tab.id == tab_id:
                return tab
        return None

    def group(self, number: int) -> Group | None:
        return next((g for g in self.groups if g.number == number), None)

    @property
    def shown_entries(self) -> list[dict]:
        return self.entries(self.shown)

    @property
    def hidden_entries(self) -> list[dict]:
        return self.entries(self.hidden)

    @property
    def only_one_shown(self) -> bool:
        return len(self.shown) == 1

    def entries(self, tabs: Iterable[Tab]) -> list[dict]:
        """The template's view of some tabs."""
        tabs = list(tabs)
        return [
            {
                "id": t.id,
                "label": t.label,
                "path": self.path_of(t),
                "kind": t.kind,
                "default": t.id == self.default.id,
                "group": t.group,
                "first": at == 0,
                "last": at == len(tabs) - 1,
            }
            for at, t in enumerate(tabs)
        ]


# ---------------------------------------------------------------- a tab's repositories


@dataclass(frozen=True)
class RepoRule:
    """One person's change to the repositories a project's or a group's tab lists for them."""

    mode: str  # EXCLUDE, ONLY or USUAL
    repos: tuple[str, ...]  # "owner/name"; none with USUAL

    @property
    def named(self) -> frozenset[str]:
        return frozenset(name.lower() for name in self.repos)

    @classmethod
    def read(cls, mode: Any, repos: Any) -> "RepoRule | None":
        """A saved row, read leniently: None (the usual repositories) when it makes no sense."""
        if mode == USUAL:
            return cls(USUAL, ())
        names = _repo_names(_strings(repos))[:MAX_TAB_REPOS]
        return cls(mode, names) if mode in (EXCLUDE, ONLY) and names else None


def repo_rule(
    mode: str, picked: Iterable[str], offered: Iterable[str], before: RepoRule | None = None
) -> RepoRule | None:
    """The choice the Repos form asks for (None: the usual repositories). `offered` is what
    could be picked: the tab's usual repositories to leave out, or every project's to choose
    from. One no longer offered is dropped if it was chosen already, and refused if it is new."""
    if mode not in (EXCLUDE, ONLY):
        if mode == "default":
            return None
        raise TabChangeError("Nothing was changed.")
    known = {name.lower(): name for name in offered}
    had = {name.lower() for name in before.repos} if before else set()
    kept = []
    for name in _repo_names(picked):
        if name.lower() in known:
            kept.append(known[name.lower()])
        elif name.lower() not in had:
            raise TabChangeError(f"{name} is not a repository this tab can list.")
    if len(kept) > MAX_TAB_REPOS:
        raise TabChangeError(f"Pick up to {MAX_TAB_REPOS} repositories.")
    if kept:
        return RepoRule(mode, tuple(kept))
    if mode == ONLY:
        raise TabChangeError("Pick at least one repository, or go back to the usual ones.")
    return None


# ---------------------------------------------------------------- reading what was saved


@dataclass
class Saved:
    """What a TabSettings row keeps, read leniently."""

    shown: list[str] = field(default_factory=list)
    known: set[str] = field(default_factory=set)  # every project key there was when saved
    involved: set[str] = field(default_factory=set)  # those the person was part of then
    groups: list[Group] = field(default_factory=list)
    default: str = MINE
    next_group: int = 1

    @classmethod
    def read(cls, data: Any) -> "Saved | None":
        if not isinstance(data, Mapping) or not data:
            return None
        groups: list[Group] = []
        seen_numbers: set[int] = set()
        for raw in _list(data.get("groups")):
            if not isinstance(raw, Mapping):
                continue
            number, name = raw.get("number"), raw.get("name")
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                continue
            if number in seen_numbers or not isinstance(name, str) or not name.strip():
                continue
            seen_numbers.add(number)
            projects = tuple(dict.fromkeys(_strings(raw.get("projects"))))
            repos = _repo_names(_strings(raw.get("repos")))[:MAX_GROUP_REPOS]
            groups.append(Group(number, name.strip()[:MAX_GROUP_NAME], projects, repos))
        next_group = data.get("next_group")
        if not isinstance(next_group, int) or isinstance(next_group, bool):
            next_group = 1
        next_group = max(next_group, max(seen_numbers, default=0) + 1)
        default = data.get("default")
        return cls(
            shown=list(dict.fromkeys(_strings(data.get("shown")))),
            known=set(_strings(data.get("known"))),
            involved=set(_strings(data.get("involved"))),
            groups=groups[:MAX_GROUPS],
            default=default if isinstance(default, str) else MINE,
            next_group=next_group,
        )

    def dump(self) -> dict:
        return {
            "version": VERSION,
            "shown": list(self.shown),
            "known": sorted(self.known),
            "involved": sorted(self.involved),
            "groups": [
                {
                    "number": g.number,
                    "name": g.name,
                    "projects": list(g.projects),
                    "repos": list(g.repos),
                }
                for g in self.groups
            ],
            "default": self.default,
            "next_group": self.next_group,
        }


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _strings(value: Any) -> list[str]:
    return [item for item in _list(value) if isinstance(item, str)]


def _repo_names(names: Iterable[str]) -> tuple[str, ...]:
    """The "owner/name" ones among `names`, each once whatever its case."""
    kept: dict[str, str] = {}
    for name in names:
        name = name.strip()
        owner, _, repo = name.partition("/")
        if owner and repo and "/" not in repo and not any(c.isspace() for c in name):
            kept.setdefault(name.lower(), name)
    return tuple(kept.values())


# ---------------------------------------------------------------- working out the tabs


def _every_tab(registry: Registry, groups: Iterable[Group]) -> list[Tab]:
    """Every tab there could be, in the order hidden ones are listed."""
    keys = set(registry.project_keys)
    tabs = [
        Tab(MINE, "Your projects", MINE_PATH, "builtin"),
        Tab(ALL, "All projects", ALL_PATH, "builtin"),
    ]
    tabs += [Tab(p.key, p.name, project_path(p.key), "project") for p in registry.projects]
    for g in groups:
        kept = Group(g.number, g.name, tuple(k for k in g.projects if k in keys), g.repos)
        tabs.append(Tab(group_id(g.number), g.name, group_path(g.number), "group", kept))
    return tabs


def resolve(
    registry: Registry,
    data: Any = None,
    involved: Iterable[str] | None = None,
    *,
    nobody: bool = False,
) -> Layout:
    """The person's tabs. `data` is their saved arrangement (TabSettings.layout, or nothing),
    `involved` the keys of the projects they are part of (None when it cannot be known just now,
    as in an outage: then nothing is taken to have changed since they saved, and someone who
    never saved sees every project). `nobody` is for a page rendered with
    no one signed in, which shows every tab as the bar always did."""
    now = None if involved is None else frozenset(involved)
    saved = Saved.read(data)
    tabs = _every_tab(registry, saved.groups if saved else ())
    by_id = {t.id: t for t in tabs}

    if saved is None:
        part_of = frozenset(registry.project_keys) if now is None else now
    else:
        part_of = frozenset(saved.involved) if now is None else now

    if nobody:
        shown_ids = [t.id for t in tabs]
        default_id = MINE
    elif saved is None:
        shown_ids = [MINE, *(p.key for p in registry.projects if p.key in part_of)]
        default_id = MINE
    else:
        shown_ids = [i for i in saved.shown if i in by_id]
        for project in registry.projects:
            if project.key in shown_ids or project.key not in part_of:
                continue
            new_project = project.key not in saved.known
            newly_part_of = project.key not in saved.involved
            if new_project or newly_part_of:
                shown_ids.append(project.key)
        if not shown_ids:
            shown_ids = [MINE]
        default_id = saved.default if saved.default in shown_ids else shown_ids[0]

    shown = tuple(by_id[i] for i in shown_ids)
    hidden = tuple(t for t in tabs if t.id not in set(shown_ids))
    groups = tuple(t.group for t in tabs if t.group is not None)
    return Layout(
        shown=shown,
        hidden=hidden,
        default=by_id[default_id],
        groups=groups,
        involved=part_of,
        next_group=saved.next_group if saved else 1,
        saved=saved is not None,
        projects=tuple((p.key, p.name) for p in registry.projects),
    )


# ---------------------------------------------------------------- changing them


class Editor:
    """One change to a person's tabs, made on the tabs they see now; `saved()` is what to keep."""

    def __init__(
        self, registry: Registry, layout: Layout, repos: Iterable[str] | None = None
    ) -> None:
        """`repos`: every repository a group may pick, "owner/name" (those of every project, as
        the tab form offers them); only needed to add or edit a group."""
        self.registry = registry
        self.layout = layout
        self.repos = {name.lower(): name for name in repos or ()}
        self.shown = [t.id for t in layout.shown]
        self.groups = list(layout.groups)
        self.default = layout.default.id
        self.next_group = layout.next_group

    def _ids(self) -> set[str]:
        return {
            MINE,
            ALL,
            *self.registry.project_keys,
            *(group_id(g.number) for g in self.groups),
        }

    def _known(self, tab_id: str) -> str:
        if tab_id not in self._ids():
            raise TabChangeError("That tab no longer exists.")
        return tab_id

    def order(self, ids: Iterable[str]) -> None:
        """The shown tabs, in this order; every other tab is hidden."""
        wanted = [i for i in dict.fromkeys(ids) if i in self._ids()]
        if not wanted:
            raise TabChangeError("Keep at least one tab shown.")
        self.shown = wanted

    def show(self, tab_id: str) -> None:
        if self._known(tab_id) not in self.shown:
            self.shown.append(tab_id)

    def hide(self, tab_id: str) -> None:
        self._known(tab_id)
        if tab_id in self.shown and len(self.shown) == 1:
            raise TabChangeError("Keep at least one tab shown.")
        if tab_id in self.shown:
            self.shown.remove(tab_id)

    def move(self, tab_id: str, step: int) -> None:
        if self._known(tab_id) not in self.shown:
            return
        at = self.shown.index(tab_id)
        to = max(0, min(len(self.shown) - 1, at + step))
        self.shown.insert(to, self.shown.pop(at))

    def make_default(self, tab_id: str) -> None:
        self._known(tab_id)
        if tab_id not in self.shown:
            self.shown.append(tab_id)  # the tab the home page opens on is always shown
        self.default = tab_id

    def _picked_repos(self, repos: Iterable[str], before: Group | None) -> tuple[str, ...]:
        """The repositories picked, by the name offered for each. One no project lists any more
        is dropped if the group had it already, and refused if it is new."""
        kept = []
        for name in _repo_names(repos):
            known = self.repos.get(name.lower())
            if known is not None:
                kept.append(known)
            elif before is None or not before.has_repo(name):
                raise TabChangeError(f"{name} is not a repository of any project here.")
        kept = list(dict.fromkeys(kept))
        if len(kept) > MAX_GROUP_REPOS:
            raise TabChangeError(f"Pick up to {MAX_GROUP_REPOS} repositories for a group.")
        return tuple(kept)

    def _clean(
        self,
        name: str,
        projects: Iterable[str],
        repos: Iterable[str] = (),
        before: Group | None = None,
    ) -> Group:
        name = " ".join(name.split())
        if not name:
            raise TabChangeError("Give the group a name.")
        if len(name) > MAX_GROUP_NAME:
            raise TabChangeError(f"Keep the group's name to {MAX_GROUP_NAME} characters.")
        keys = set(self.registry.project_keys)
        picked = set(projects)
        kept = tuple(k for k in self.registry.project_keys if k in picked and k in keys)
        picked_repos = self._picked_repos(repos, before)
        if not kept and not picked_repos:
            raise TabChangeError("Pick at least one project or repository for the group.")
        return Group(before.number if before else self.next_group, name, kept, picked_repos)

    def add_group(self, name: str, projects: Iterable[str], repos: Iterable[str] = ()) -> int:
        if len(self.groups) >= MAX_GROUPS:
            raise TabChangeError(f"You can have up to {MAX_GROUPS} groups.")
        group = self._clean(name, projects, repos)
        self.next_group += 1
        self.groups.append(group)
        self.shown.append(group_id(group.number))
        return group.number

    def edit_group(
        self, number: int, name: str, projects: Iterable[str], repos: Iterable[str] = ()
    ) -> None:
        for at, group in enumerate(self.groups):
            if group.number == number:
                self.groups[at] = self._clean(name, projects, repos, before=group)
                return
        raise TabChangeError("That group no longer exists.")

    def delete_group(self, number: int) -> None:
        before = len(self.groups)
        self.groups = [g for g in self.groups if g.number != number]
        if len(self.groups) == before:
            raise TabChangeError("That group no longer exists.")
        self.shown = [i for i in self.shown if i != group_id(number)] or [MINE]

    def saved(self) -> dict:
        """What to keep: the shown tabs, the groups, the tab opened first, and which projects
        there were and which the person was part of, so that one added or joined later can be
        told apart from one they hid."""
        default = self.default if self.default in self.shown else self.shown[0]
        return Saved(
            shown=list(self.shown),
            known=set(self.registry.project_keys),
            involved=set(self.layout.involved),
            groups=self.groups,
            default=default,
            next_group=self.next_group,
        ).dump()
