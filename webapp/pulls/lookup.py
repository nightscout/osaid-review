"""Finding the pull request a page or a POST is about, from the address."""

from django.http import Http404

from github import GitHubUnavailable, NotFound
from github.gateway import Gateway

from . import sync
from .membership import Resolution, resolve
from .models import PullRequest


def load_pull(
    resolution: Resolution, number: int, gateway: Gateway, *, force: bool = False
) -> PullRequest:
    """The saved pull request, read again from GitHub when it is old (or when `force`). Raises
    Http404 when there is no such pull request and GitHubUnavailable when there is no saved
    copy and GitHub cannot be reached; with a saved copy, a failed read keeps it."""
    pr = PullRequest.objects.filter(repo__iexact=resolution.repo, number=number).first()
    if pr is None or (pr.is_open and (force or sync.is_stale_at(pr.seen_at))):
        try:
            pr = sync.store_pull(gateway.get_pull(resolution.repo, number))
        except NotFound:
            if pr is None:
                raise Http404("No such pull request.") from None
        except GitHubUnavailable:
            if pr is None:
                raise
    return pr


def find(
    owner: str, repo: str, number: int, gateway: Gateway, *, force: bool = False
) -> tuple[Resolution, PullRequest]:
    """The repository's resolution and the pull request in it. Raises Http404 for a repository
    that belongs to no project (or cannot be read) and for a pull request that is not there, and
    GitHubUnavailable when GitHub is needed and cannot be reached."""
    resolution = resolve(f"{owner}/{repo}", gateway=gateway)
    if not resolution.members or not resolution.readable:
        raise Http404("This repository is not part of a project.")
    return resolution, load_pull(resolution, number, gateway, force=force)
