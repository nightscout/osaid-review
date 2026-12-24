"""Who may read each private repository, worked out ahead of time so that no page asks GitHub
(accounts.repo_access reads only what is saved here, housekeeping.models.RepoReader).

- When someone signs in (accounts.adapter), every private repository the app knows of is checked
  for them, with their own GitHub token where the App is not installed. Only a first sign-in
  waits for it; after that it runs in the background (accounts.recheck).
- Every housekeeping run checks again for everyone who has signed in, as the App's
  installation (`collaborators/<login>/permission`). Without the person's own token, a
  repository the App is not installed on cannot be answered, so the answer their last sign-in
  saved is kept.

A page of one repository found since the person's last check checks that repository on the
spot, once, and saves the answer (`check_one`); lists leave it out until the next check.

A repository is checked only when who may see it depends on it (`needs_a_reader_check`: not known
to be public, or one the App cannot read). The checks run a few at a time. An answer GitHub could
not give is not saved, so the last one stands; with none, the repository stays hidden. That
includes one only the person's own token could give, once it has expired (8 hours at most, in a
session of 7 days).

Someone given or refused access on GitHub sees the change after their next sign-in or the next
housekeeping run (every 6 hours)."""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from django.contrib.auth import get_user_model
from django.db import connections
from django.utils import timezone

from github import GitHubError, get_gateway
from github.gateway import PUBLIC, at_least
from housekeeping import state
from housekeeping.models import RepoReader
from osaid_review import timing

from .access import app_reads
from .repo_access import names_to_check, needs_a_reader_check

logger = logging.getLogger(__name__)

WORKERS = 6  # GitHub calls at once, for one person


def answers(login: str) -> dict[str, bool]:
    """The saved answers for the person: lower-cased "owner/name" to whether they may read it."""
    return dict(RepoReader.objects.filter(login=login.lower()).values_list("repo", "allowed"))


def _to_check(signing_in: bool) -> list[str]:
    """The repositories whose readers matter. Call with a housekeeping snapshot held."""
    from pulls.models import Repository

    rows = {row.full_name.lower(): row for row in Repository.objects.all()}
    gateway = get_gateway()
    found = []
    for key, name in names_to_check().items():
        row = rows.get(key)
        name = row.full_name if row is not None else name
        if not needs_a_reader_check(name, row):
            continue
        if not signing_in:
            try:
                if gateway.visibility(name) == PUBLIC:
                    continue  # the App is not installed: only their own token can tell
            except (AttributeError, GitHubError):
                pass
        found.append(name)
    return found


def _ask(
    names: list[str], login: str, token: str | None, workers: int = WORKERS
) -> dict[str, bool | None]:
    gateway = get_gateway()
    held = state.snapshot()

    def one(name: str) -> bool | None:
        try:
            with state.using(held):
                allowed = at_least(gateway.repo_permission(name, login, token), "read")
                if not allowed and token is None and not app_reads(gateway, name):
                    return None  # only their own token could say: not a no
                return allowed
        except GitHubError:
            return None  # not saved: the last answer stands
        finally:
            connections.close_all()  # this worker thread's own, if it opened one

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {name: pool.submit(copy_context().run, one, name) for name in names}
        return {name.lower(): future.result() for name, future in futures.items()}


@timing.timed("repo_readers")
def refresh(
    login: str,
    token: str | None = None,
    *,
    signing_in: bool = False,
    names: list[str] | None = None,
    workers: int = WORKERS,
) -> tuple[int, int]:
    """Check every private repository for the person and save the answers. `token` is their
    own GitHub token, where there is one (at sign-in). Housekeeping (`signing_in` False) leaves
    out the repositories the App is not installed on, whose last answer stands. `names` is the
    list to check when the caller already worked it out (housekeeping, once for everyone);
    otherwise it is worked out here. `workers` is how many GitHub calls
    to make at once. Returns (answers saved, of which yes)."""
    if not login:
        return 0, 0
    if names is None:
        with state.using(state.snapshot()):
            names = _to_check(signing_in)
    if not names:
        return 0, 0
    found = _ask(names, login, token, workers)
    now = timezone.now()
    rows = [
        RepoReader(login=login.lower(), repo=repo, allowed=allowed, checked_at=now)
        for repo, allowed in found.items()
        if allowed is not None
    ]
    RepoReader.objects.bulk_create(
        rows,
        update_conflicts=True,
        unique_fields=["login", "repo"],
        update_fields=["allowed", "checked_at"],
    )
    return len(rows), sum(1 for row in rows if row.allowed)


@timing.timed("repo_reader_check")
def check_one(login: str, full_name: str, token: str | None) -> bool | None:
    """Check one repository for the person and save the answer (accounts.repo_access, for a
    page of a repository found since their last check). None when GitHub could not say."""
    if not login:
        return None
    allowed = _ask([full_name], login, token)[full_name.lower()]
    if allowed is not None:
        RepoReader.objects.update_or_create(
            login=login.lower(),
            repo=full_name.lower(),
            defaults={"allowed": allowed, "checked_at": timezone.now()},
        )
    return allowed


def refresh_everyone() -> str:
    """The housekeeping step: check again for everyone who has signed in. Which repositories to
    check is the same for everyone, so it is worked out once for the run, not once per person."""
    logins = list(
        get_user_model()
        .objects.filter(is_active=True, last_login__isnull=False)
        .values_list("username", flat=True)
    )
    names: list[str] = []
    if logins:
        with state.using(state.snapshot()):
            names = _to_check(signing_in=False)
    people = saved = yes = 0
    for login in logins:
        done, allowed = refresh(login, names=names)
        people += 1
        saved += done
        yes += allowed
    return f"{people} people: {saved} answers saved, {yes} can read"
