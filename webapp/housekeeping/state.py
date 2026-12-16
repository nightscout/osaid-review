"""Reading and writing what housekeeping learned (housekeeping.models). Everything in the app
that needs to know where an App is installed asks here, and only housekeeping writes.

Each question is a query. Code that asks many of them at once, from threads that should hold no
database connection (the pull request sync's reads: pulls.sync), takes a `snapshot` first and
runs the threads `using` it: inside, the questions are answered from the snapshot and touch no
database."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import ALL, Fact, Installation

_HOME_FACT = "home_reads_public:"
_PRIVACY_FACT = "repo_privacy:"

# What repo_privacy answers
PUBLIC = "public"
PRIVATE = "private"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Snapshot:
    """Everything the read questions below are answered from, as it was when it was taken."""

    installations: tuple[Installation, ...]
    home_reads_public: frozenset[str]  # the connections whose home installation reads public
    # connection -> {"public": [...], "private": [...]}, lower-cased names (save_repo_privacy)
    repo_privacy: dict | None = None


_held: ContextVar[Snapshot | None] = ContextVar("housekeeping_snapshot", default=None)


def snapshot() -> Snapshot:
    """What housekeeping has saved, read now (two queries)."""
    facts = list(
        Fact.objects.filter(
            Q(name__startswith=_HOME_FACT) | Q(name__startswith=_PRIVACY_FACT)
        ).values_list("name", "value")
    )
    return Snapshot(
        installations=tuple(Installation.objects.all()),
        home_reads_public=frozenset(
            name.removeprefix(_HOME_FACT)
            for name, value in facts
            if name.startswith(_HOME_FACT) and value is True
        ),
        repo_privacy={
            name.removeprefix(_PRIVACY_FACT): value
            for name, value in facts
            if name.startswith(_PRIVACY_FACT)
        },
    )


@contextmanager
def using(held: Snapshot | None) -> Iterator[None]:
    """Answer this thread's questions from `held` inside, without the database. None changes
    nothing."""
    token = _held.set(held)
    try:
        yield
    finally:
        _held.reset(token)


def _home_fact(connection: str) -> str:
    return f"{_HOME_FACT}{connection}"


def _installation(connection: str, account: str) -> Installation | None:
    held = _held.get()
    if held is None:
        return Installation.objects.filter(connection=connection, account__iexact=account).first()
    account = account.lower()
    for row in held.installations:
        if row.connection == connection and row.account.lower() == account:
            return row
    return None


def installation_for_repo(connection: str, full_name: str) -> int | None:
    """The connection's installation that covers the repository ("owner/name"), or None."""
    row = _installation(connection, full_name.partition("/")[0])
    return row.installation_id if row is not None and row.covers(full_name) else None


def installation_for_account(connection: str, account: str) -> int | None:
    """The connection's installation on an organisation or user, or None."""
    row = _installation(connection, account)
    return row.installation_id if row is not None else None


def installed_accounts(connection: str) -> list[str]:
    return list(
        Installation.objects.filter(connection=connection)
        .order_by("account")
        .values_list("account", flat=True)
    )


def installation_ids(connection: str) -> list[int]:
    """The connection's installations, as the installations step last saved them."""
    return list(
        Installation.objects.filter(connection=connection)
        .order_by("installation_id")
        .values_list("installation_id", flat=True)
    )


def home_reads_public(connection: str) -> bool:
    held = _held.get()
    if held is not None:
        return connection in held.home_reads_public
    fact = Fact.objects.filter(name=_home_fact(connection)).first()
    return fact is not None and fact.value is True


def save_installations(connection: str, found: list[dict]) -> int:
    """Replace the connection's installations with what GitHub listed (all of it, in one
    transaction, so a reader never sees half). Returns how many there are."""
    now = timezone.now()
    rows = [
        Installation(
            connection=connection,
            installation_id=entry["id"],
            account=entry["account"],
            account_type=entry.get("account_type") or "",
            selection=entry["selection"],
            repositories=sorted(entry.get("repositories") or [])
            if entry["selection"] != ALL
            else [],
            seen_at=now,
        )
        for entry in found
    ]
    with transaction.atomic():
        Installation.objects.filter(connection=connection).delete()
        Installation.objects.bulk_create(rows)
    return len(rows)


def _privacy_lists(connection: str) -> dict:
    held = _held.get()
    if held is not None and held.repo_privacy is not None:
        value = held.repo_privacy.get(connection)
    else:
        fact = Fact.objects.filter(name=f"{_PRIVACY_FACT}{connection}").first()
        value = fact.value if fact is not None else None
    return value if isinstance(value, dict) else {}


def repo_privacy(connection: str, full_name: str) -> str:
    """Whether the repository is public or private, as the connection's installations listed it
    at the last housekeeping run (save_repo_privacy): PUBLIC, PRIVATE, or UNKNOWN for one they did
    not list (not installed there, or new since). Only an installation's own listing says it:
    nothing here is ever asked of GitHub."""
    lists = _privacy_lists(connection)
    name = full_name.lower()
    if name in (lists.get("private") or ()):
        return PRIVATE
    if name in (lists.get("public") or ()):
        return PUBLIC
    return UNKNOWN


def save_repo_privacy(connection: str, found: dict[str, bool]) -> tuple[int, int]:
    """Keep which repositories the connection's installations cover are private and which are
    public (`found`: lower-cased name to private). Returns how many of each."""
    private = sorted(name for name, hidden in found.items() if hidden)
    public = sorted(name for name, hidden in found.items() if not hidden)
    Fact.objects.update_or_create(
        name=f"{_PRIVACY_FACT}{connection}",
        defaults={"value": {"private": private, "public": public}, "checked_at": timezone.now()},
    )
    return len(private), len(public)


def save_home_reads_public(connection: str, reads: bool) -> None:
    Fact.objects.update_or_create(
        name=_home_fact(connection), defaults={"value": reads, "checked_at": timezone.now()}
    )
