"""How a repository is named on a page: by its name alone ("TandemKit"), not "owner/name".

The owner stays in the data and in every URL; only what is displayed changes. The page gives the
element the full name as its `title`, so hovering shows it. The owner is still shown where it is
the information itself:

* a fork: "example-dev's fork" (`fork_phrase`, `head_phrase`);
* an access rule, which names exactly where ("write access to example-org/app"): those
  sentences are made where the rule is, and do not go through here;
* two repositories with the same name on one page, which `clashing` finds and `display` then
  shows in full.

Pure text functions, so templates (through the `repo_tags` library) and Python that builds a
sentence use the same ones.
"""

from collections.abc import Iterable


def owner_of(full_name: str) -> str:
    """The owner of "owner/name"; "" for a text without one."""
    owner, slash, _ = (full_name or "").partition("/")
    return owner if slash else ""


def short_name(full_name: str) -> str:
    """The repository without its owner: "TandemKit"."""
    return (full_name or "").rpartition("/")[2]


def same(one: str, other: str) -> bool:
    """Whether two full names are the same repository (GitHub ignores case)."""
    return (one or "").lower() == (other or "").lower()


def clashing(repos: Iterable[str]) -> frozenset[str]:
    """The names (lower case) that more than one of `repos` goes by: "kit" for example-org/Kit
    and example-dev/Kit. A page that shows repositories computes this over every one it
    shows and hands it to `display`; the same repository twice is no clash."""
    found: dict[str, set[str]] = {}
    for repo in repos:
        if repo:
            found.setdefault(short_name(repo).lower(), set()).add(repo.lower())
    return frozenset(name for name, full in found.items() if len(full) > 1)


def display(full_name: str, clash: Iterable[str] = ()) -> str:
    """What the page says for a repository: its name, or "owner/name" when another repository
    on the page goes by the same name (`clash`, from `clashing`)."""
    name = short_name(full_name)
    return full_name if name.lower() in clash and owner_of(full_name) else name


def fork_phrase(fork: str, parent: str = "") -> str:
    """Whose fork it is: "example-dev's fork". A fork named otherwise than the repository it was
    forked from says its name as well: "example-dev's fork (my-kit)"."""
    owner = owner_of(fork)
    phrase = f"{owner}'s fork" if owner else "a fork"
    name = short_name(fork)
    if parent and name and name.lower() != short_name(parent).lower():
        phrase += f" ({name})"
    return phrase


def head_phrase(head: str, base: str, clash: Iterable[str] = ()) -> str:
    """The repository a pull request's code comes from: the name alone when it is the pull
    request's own repository, whose fork it is when it is another."""
    if same(head, base):
        return display(head, clash)
    return fork_phrase(head, base)
