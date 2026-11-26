"""The changed files as a tree, and which of them are tests.

`build_tree` turns the flat list GitHub sends into folders and files the way the Files changed
page lists them: folders first, then files, each in alphabetical order, and a folder that holds
only one other folder is joined with it ("a/b/c"), as on GitHub. It only builds the structure;
templates draw it.
"""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from github.gateway import FileChange

# The icon a FileChange.status gets
ICON_ADDED, ICON_MODIFIED, ICON_REMOVED, ICON_RENAMED = "added", "modified", "removed", "renamed"
_ICONS = {
    "added": ICON_ADDED,
    "copied": ICON_ADDED,
    "removed": ICON_REMOVED,
    "renamed": ICON_RENAMED,
}


def file_anchor(path: str) -> str:
    """A fragment identifier for a file's section of the page: the same for the same path, always
    a valid id (paths may hold characters an id should not)."""
    digest = hashlib.sha1(path.encode("utf-8"), usedforsecurity=False).hexdigest()
    return f"f-{digest[:12]}"


def status_icon(status: str) -> str:
    return _ICONS.get(status, ICON_MODIFIED)


@dataclass(frozen=True)
class Node:
    """A folder (`file` is None; `name` may hold several levels, "a/b/c") or a changed file."""

    name: str
    path: str  # the folder's full path, or the file's
    children: tuple["Node", ...] = ()
    file: FileChange | None = None
    anchor: str = ""  # files only
    icon: str = ""  # files only: ICON_ADDED, ICON_MODIFIED, ICON_REMOVED or ICON_RENAMED

    @property
    def is_dir(self) -> bool:
        return self.file is None

    @property
    def file_count(self) -> int:
        """Changed files in this node and below."""
        return 1 if self.file else sum(child.file_count for child in self.children)


@dataclass
class _Folder:
    folders: dict[str, "_Folder"] = field(default_factory=dict)
    files: list[tuple[str, FileChange]] = field(default_factory=list)


def _sorted(names: Iterable[str]) -> list[str]:
    return sorted(names, key=lambda name: (name.casefold(), name))


def _file_node(name: str, change: FileChange) -> Node:
    return Node(
        name=name,
        path=change.path,
        file=change,
        anchor=file_anchor(change.path),
        icon=status_icon(change.status),
    )


def _folder_nodes(folder: _Folder, prefix: str) -> tuple[Node, ...]:
    nodes = []
    for name in _sorted(folder.folders):
        child, label = folder.folders[name], name
        # Join a chain of folders that each hold nothing but the next one
        while len(child.folders) == 1 and not child.files:
            next_name, child = next(iter(child.folders.items()))
            label = f"{label}/{next_name}"
        path = f"{prefix}{label}"
        nodes.append(Node(name=label, path=path, children=_folder_nodes(child, f"{path}/")))
    for name, change in sorted(folder.files, key=lambda item: (item[0].casefold(), item[0])):
        nodes.append(_file_node(name, change))
    return tuple(nodes)


def build_tree(files: Sequence[FileChange]) -> list[Node]:
    """The files as a forest: folders (nested, single-child chains joined) before files."""
    root = _Folder()
    for change in files:
        *folders, name = [part for part in change.path.split("/") if part] or [change.path]
        folder = root
        for part in folders:
            folder = folder.folders.setdefault(part, _Folder())
        folder.files.append((name, change))
    return list(_folder_nodes(root, ""))


def is_test_path(path: str, patterns: Iterable[str]) -> bool:
    """Whether `path` matches any pattern: fnmatch against the whole path, case-sensitive, with
    `*` also matching "/"."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)
