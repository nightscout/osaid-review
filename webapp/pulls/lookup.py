"""Finding the pull request a page or a POST is about, from the address.

An address names the repository by name, never by GitHub's id. A name the repository had before a
rename or a transfer still finds it; the pages then send the browser to the address under its
name now (`Renamed`)."""

from dataclasses import replace

from django.http import Http404

from accounts import repo_access
from github import GitHubUnavailable, NotFound
from github.gateway import Gateway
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
    and its answer is handed to the page, which then does not ask again.

    `strict` (the start of a run) always reads from GitHub and never keeps the saved copy: any
    failure raises Unconfirmed. Its read is never answered from the page's copy either; GitHub
    is asked each time (an ETag only lets it answer "unchanged")."""
    pr = _saved(resolution.repo, number)
    if strict:
        try:
            return _read(resolution, number, gateway)
        except (GitHubUnavailable, NotFound):
            raise Unconfirmed(resolution, pr) from None
    if pr is None or (pr.is_open and (force or sync.is_stale_at(pr.seen_at))):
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
    that belongs to no project (or cannot be read) and for a pull request that is not there, and
    GitHubUnavailable when GitHub is needed and cannot be reached. With `follow_renames` (a page,
    not a POST), an address that names the repository by a name it had raises Renamed, before
    the pull request is read.

    `strict` (the start of a run) asks GitHub about both now, whatever is saved: the repository
    (one call: which projects it belongs to, private, fork) and the pull request (open or
    closed, head, author). When GitHub cannot be reached for either, or says the pull request is
    not there, it raises Unconfirmed: nothing is answered from a saved copy."""
    full_name = f"{owner}/{repo}"
    viewer = repo_access.current()
    if viewer.name_hidden(full_name):
        raise Http404(NOT_IN_A_PROJECT)
    if strict:
        listings = Listings.load(gateway=gateway)
        try:
            resolution = resolve(full_name, listings=listings, gateway=gateway, live=True)
        except GitHubUnavailable:
            known = membership.saved(full_name, listings)
            raise Unconfirmed(known, _saved(known.repo if known else full_name, number)) from None
    else:
        resolution = resolve(full_name, gateway=gateway)
    if not viewer.everything:
        # A project the person may not see is not one the repository is part of, for them
        resolution = replace(resolution, members=viewer.members(resolution.members))
        if viewer.name_hidden(resolution.repo):
            raise Http404(NOT_IN_A_PROJECT)
    if not resolution.members or not resolution.readable:
        raise Http404(NOT_IN_A_PROJECT)
    if follow_renames and not same_repo(resolution.repo, full_name):
        raise Renamed(resolution.repo)
    return resolution, load_pull(resolution, number, gateway, force=force, strict=strict)
