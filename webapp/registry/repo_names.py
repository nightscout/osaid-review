"""How a repository is named on a page: in full, "owner/name" ("example-org/TandemKit").

The owner is part of what a repository is called, so it is shown wherever the repository is
(the page gives the element the full name as its `title` too). A fork also says whose it is:
"example-dev's fork" (`fork_phrase`, `head_phrase`), beside the name of the repository it was
forked from. An access rule says exactly where ("write access to example-org/app"): those
sentences are made where the rule is, and go through here the same way.

Pure text functions, so templates (through the `repo_tags` library) and Python that builds a
sentence use the same ones.
"""


def owner_of(full_name: str) -> str:
    """The owner of "owner/name"; "" for a text without one."""
    owner, slash, _ = (full_name or "").partition("/")
    return owner if slash else ""


def short_name(full_name: str) -> str:
    """The repository without its owner: "TandemKit" (for telling whether a fork was renamed)."""
    return (full_name or "").rpartition("/")[2]


def same(one: str, other: str) -> bool:
    """Whether two full names are the same repository (GitHub ignores case)."""
    return (one or "").lower() == (other or "").lower()


def display(full_name: str) -> str:
    """What the page says for a repository: "owner/name"."""
    return full_name or ""


def fork_phrase(fork: str, parent: str = "") -> str:
    """Whose fork it is: "example-dev's fork". A fork named otherwise than the repository it was
    forked from says its name as well: "example-dev's fork (my-kit)"."""
    owner = owner_of(fork)
    phrase = f"{owner}'s fork" if owner else "a fork"
    name = short_name(fork)
    if parent and name and name.lower() != short_name(parent).lower():
        phrase += f" ({name})"
    return phrase


def head_phrase(head: str, base: str) -> str:
    """The repository a pull request's code comes from: its full name when it is the pull
    request's own repository, whose fork it is when it is another."""
    if same(head, base):
        return display(head)
    return fork_phrase(head, base)
