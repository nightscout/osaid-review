"""Finding the pull request a page or a POST is about, from the address.

An address names the repository by name, never by GitHub's id. A name the repository had before a
rename or a transfer still finds it; the pages then send the browser to the address under its
name now (`Renamed`).

An address also opens a pull request in a public fork that belongs to no project only because its
projects take no forks, when the fork's owner may use osaid-review themselves
(`shown_by_address`): it is shown, and nothing is offered on it. The lists never show it."""

from dataclasses import replace

from django.conf import settings
from django.http import Http404

from accounts import access, repo_access
from github import GitHubUnavailable, NotFound
from github.gateway import Gateway
from osaid_review import caching, timing
from registry.model import same_repo

from . import membership, repositories, sync
from .membership import Listings, Resolution, resolve
from .models import PullRequest
from .prdata import PullData

NOT_IN_A_PROJECT = "This repository is not part of a project."


class Unconfirmed(Exception):
    """A read that had to be live (`strict`: the start of a run) failed: GitHub could not be
    reached, or said the pull request is not there. Carries what is saved, either of which may
    be None, for the page that says so."""

    def __init__(self, resolution: Resolution | None, saved: PullRequest | None) -> None:
        super().__init__("GitHub could not confirm the pull request")
        self.resolution = resolution
        self.saved = saved


class Renamed(Exception):
    """The address names the repository by a name it had: `full_name` is its name now."""

    def __init__(self, full_name: str) -> None:
        super().__init__(f"the repository is called {full_name} now")
        self.full_name = full_name


OWNER_KEY = "fork-owner"  # the cache's prefix for `owner_may_use`


def owner_may_use(login: str, gateway: Gateway) -> bool:
    """Whether the GitHub account `login` may use osaid-review (accounts.access.may_use), kept in
    the cache for settings.ACCESS_RECHECK_SECONDS, so a fork's pages do not ask GitHub about its
    owner at every view, and the forks of someone who no longer passes any rule (or whose grant
    was taken away) stop opening within that time. Raises GitHubUnavailable, keeping nothing."""
    name = caching.key(OWNER_KEY, login.lower())
    known = caching.get(name)
    if isinstance(known, bool):
        return known
    allowed = access.may_use(gateway, login)
    caching.set(name, allowed, settings.ACCESS_RECHECK_SECONDS)
    return allowed


def shown_by_address(resolution: Resolution, listings: Listings, gateway: Gateway) -> Resolution:
    """`resolution`, or for a public fork that belongs to no project only because the projects of
    its nearest listed ancestor take no forks, and whose owner may use osaid-review
    (`owner_may_use`), the same with those projects as members that only show it
    (Member.forks_off). Its pull requests then open by their address, under those projects, and
    nothing is offered on them: no test (pulls.access.applicable), no autofill, no agentic review.
    The lists, the API's lists and what is saved of the repository stay as `resolve` gave them.

    Asks about the owner only for such a fork. Raises GitHubUnavailable when that must be asked
    of GitHub and cannot be."""
    if (
        resolution.members
        or not resolution.readable
        or resolution.private
        or not resolution.fork
        or not resolution.ancestor
    ):
        return resolution
    owner = resolution.repo.split("/", 1)[0]
    if not owner_may_use(owner, gateway):
        return resolution
    shown = tuple(replace(m, forks_off=True) for m in listings.listing(resolution.ancestor))
    return replace(resolution, members=shown)


def _saved(repo: str, number: int) -> PullRequest | None:
    return repositories.saved_pull(repo, number)


def _read(resolution: Resolution, number: int, gateway: Gateway) -> PullRequest:
    """The pull request from GitHub now, saved, and its answer handed to the page's reads."""
    detail = gateway.get_pull_detail(resolution.repo, number)
    pr = sync.store_pull(detail.info, asked=resolution.repo)
    PullData(pr, gateway).keep_detail(detail)
    return pr


def load_pull(
    resolution: Resolution,
    number: int,
    gateway: Gateway,
    *,
    force: bool = False,
    strict: bool = False,
) -> PullRequest:
    """The saved pull request, read again from GitHub when it is old (or when `force`). Raises
    Http404 when there is no such pull request and GitHubUnavailable when there is no saved
    copy and GitHub cannot be reached; with a saved copy, a failed read keeps it, and marks it
    `saved_copy`.

    The read is the one the pull request's page makes for itself (PullData.detail: the full
    pull request, asked with the ETag of the last answer, so an unchanged one costs nothing),
    and its answer is handed to the page, which then does not ask again. Where the page checks
    GitHub after it is sent (settings.PULLS_PAGE_REFRESH "background"), a saved pull request is
    not read here unless `force`: the page shows it at once and checks it afterwards.

    `strict` (the start of a run) always reads from GitHub and never keeps the saved copy: any
    failure raises Unconfirmed. Its read is never answered from the page's copy either; GitHub
    is asked each time (an ETag only lets it answer "unchanged")."""
    pr = _saved(resolution.repo, number)
    if strict:
        try:
            return _read(resolution, number, gateway)
        except (GitHubUnavailable, NotFound):
            raise Unconfirmed(resolution, pr) from None
    # Where the page checks GitHub after it is sent (pulls.pagerefresh), a saved pull request is
    # drawn as saved: PullData serves its saved reads and has the old ones read again
    after_page = settings.PULLS_PAGE_REFRESH != "inline"
    if pr is None or (pr.is_open and (force or (not after_page and sync.is_stale_at(pr.seen_at)))):
        try:
            pr = _read(resolution, number, gateway)
        except NotFound:
            if pr is None:
                raise Http404("No such pull request.") from None
            pr.saved_copy = True
        except GitHubUnavailable:
            if pr is None:
                raise
            pr.saved_copy = True
    return pr


@timing.timed("pull_find")
def find(
    owner: str,
    repo: str,
    number: int,
    gateway: Gateway,
    *,
    force: bool = False,
    strict: bool = False,
    follow_renames: bool = False,
) -> tuple[Resolution, PullRequest]:
    """The repository's resolution and the pull request in it. Raises Http404 for a repository
    that belongs to no project (or cannot be read) and is not shown by its address either
    (`shown_by_address`), and for a pull request that is not there, and GitHubUnavailable when
    GitHub is needed and cannot be reached. With `follow_renames` (a page, not a POST), an
    address that names the repository by a name it had raises Renamed, before the pull request
    is read.

    `strict` (the start of a run) asks GitHub about both now, whatever is saved: the repository
    (one call: which projects it belongs to, private, fork) and the pull request (open or
    closed, head, author). When GitHub cannot be reached for either, or says the pull request is
    not there, it raises Unconfirmed: nothing is answered from a saved copy."""
    full_name = f"{owner}/{repo}"
    viewer = repo_access.current()
    if viewer.name_hidden(full_name, check_unsaved=True):
        raise Http404(NOT_IN_A_PROJECT)
    listings = Listings.load(gateway=gateway)
    if strict:
        try:
            resolution = resolve(full_name, listings=listings, gateway=gateway, live=True)
            resolution = shown_by_address(resolution, listings, gateway)
        except GitHubUnavailable:
            known = membership.saved(full_name, listings)
            raise Unconfirmed(known, _saved(known.repo if known else full_name, number)) from None
    else:
        resolution = resolve(full_name, listings=listings, gateway=gateway)
        resolution = shown_by_address(resolution, listings, gateway)
    if not viewer.everything:
        # A project the person may not see is not one the repository is part of, for them
        resolution = replace(resolution, members=viewer.members(resolution.members))
        if viewer.name_hidden(resolution.repo, check_unsaved=True):
            raise Http404(NOT_IN_A_PROJECT)
    if not resolution.members or not resolution.readable:
        raise Http404(NOT_IN_A_PROJECT)
    if follow_renames and not same_repo(resolution.repo, full_name):
        raise Renamed(resolution.repo)
    return resolution, load_pull(resolution, number, gateway, force=force, strict=strict)
