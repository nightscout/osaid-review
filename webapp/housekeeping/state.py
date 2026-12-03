"""Reading and writing what housekeeping learned (housekeeping.models). Everything in the app
that needs to know where an App is installed asks here, and only housekeeping writes."""

from django.db import transaction
from django.utils import timezone

from .models import ALL, Fact, Installation


def _home_fact(connection: str) -> str:
    return f"home_reads_public:{connection}"


def installation_for_repo(connection: str, full_name: str) -> int | None:
    """The connection's installation that covers the repository ("owner/name"), or None."""
    owner = full_name.partition("/")[0]
    row = Installation.objects.filter(connection=connection, account__iexact=owner).first()
    return row.installation_id if row is not None and row.covers(full_name) else None


def installation_for_account(connection: str, account: str) -> int | None:
    """The connection's installation on an organisation or user, or None."""
    row = Installation.objects.filter(connection=connection, account__iexact=account).first()
    return row.installation_id if row is not None else None


def installed_accounts(connection: str) -> list[str]:
    return list(
        Installation.objects.filter(connection=connection)
        .order_by("account")
        .values_list("account", flat=True)
    )


def home_reads_public(connection: str) -> bool:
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


def save_home_reads_public(connection: str, reads: bool) -> None:
    Fact.objects.update_or_create(
        name=_home_fact(connection), defaults={"value": reads, "checked_at": timezone.now()}
    )
