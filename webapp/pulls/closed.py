"""Whether the pull requests the lists' sync marked closed were merged.

A pull request that leaves a complete open list is marked closed by `sync` with `merge_unread`
set: the list cannot say whether it was merged, and that read is not made there, because a page
view may be waiting on it. Housekeeping's closed_pulls step reads each such pull request from
GitHub (one request each, newest update first, at most MAX_PER_RUN a run) and saves it as GitHub
describes it, which clears the mark. One GitHub will not show (NotFound: deleted, or private and no
longer readable) keeps its saved state and loses the mark, so it is not asked about every run. An
outage stops the step: what was read is kept, and the rest is read on the next run.
"""

from github import GitHubUnavailable, NotFound
from github.gateway import Gateway

from . import sync
from .models import PullRequest

MAX_PER_RUN = 500


def settle(gateway: Gateway, limit: int = MAX_PER_RUN) -> str:
    """Read the pull requests marked `merge_unread` from GitHub and save what it says. Returns a
    line for the housekeeping run. Raises GitHubUnavailable (after saving what was read) when
    GitHub cannot be reached."""
    unread = list(
        PullRequest.objects.filter(merge_unread=True)
        .select_related("repository")
        .order_by("-updated_at", "pk")[:limit]
    )
    merged = closed = reopened = unreadable = 0
    for pr in unread:
        repo = pr.repo
        try:
            info = gateway.get_pull(repo, pr.number)
        except NotFound:
            PullRequest.objects.filter(pk=pr.pk).update(merge_unread=False)
            unreadable += 1
            continue
        except GitHubUnavailable as error:
            left = PullRequest.objects.filter(merge_unread=True).count()
            raise GitHubUnavailable(
                f"{error} (read {merged} merged, {closed} closed, {reopened} open; {left} left)"
            ) from error
        sync.store_pull(info, asked=repo)
        if info.merged:
            merged += 1
        elif info.state == "open":
            reopened += 1
        else:
            closed += 1
    left = PullRequest.objects.filter(merge_unread=True).count()
    return (
        f"{merged} merged, {closed} closed without merging, {reopened} open again, "
        f"{unreadable} not readable; {left} left for the next run"
    )
