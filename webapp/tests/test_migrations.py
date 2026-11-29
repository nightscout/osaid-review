"""Migrations that move data, run for real: the database is taken back to the migration before,
rows are made the way that schema had them, and the migration is applied over them."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

# Every test here changes the schema, which SQLite cannot do inside the transaction a test
# usually runs in
pytestmark = pytest.mark.django_db(transaction=True)


def _latest() -> list[tuple[str, str]]:
    executor = MigrationExecutor(connection)
    return executor.loader.graph.leaf_nodes()


@contextmanager
def at(*targets: tuple[str, str]) -> Iterator["Migrator"]:
    """The database as it was at `targets`; back at the latest migrations afterwards, whatever
    happens."""
    executor = MigrationExecutor(connection)
    executor.migrate(list(targets))
    try:
        yield Migrator(list(targets))
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(_latest())


class Migrator:
    def __init__(self, at: list[tuple[str, str]]) -> None:
        self.at = at

    @property
    def apps(self):
        """The models as they were at the migration the database is at now."""
        return MigrationExecutor(connection).loader.project_state(self.at).apps

    def to(self, *targets: tuple[str, str]):
        """Apply the migrations up to `targets`; the models as they are then."""
        executor = MigrationExecutor(connection)
        executor.migrate(list(targets))
        self.at = list(targets)
        return self.apps


def _pull(apps, repo: str, number: int, **fields):
    now = timezone.now()
    values = {
        "title": "A change",
        "author_login": "example-dev",
        "head_ref": "change",
        "head_sha": "a" * 40,
        "base_ref": "main",
        "updated_at": now,
        "seen_at": now,
        **fields,
    }
    return apps.get_model("pulls", "PullRequest").objects.create(repo=repo, number=number, **values)


def test_audit_events_are_linked_to_the_saved_pull_request_they_name():
    with at(("pulls", "0004_refresh_cooldown"), ("runs", "0002_testrun_runner_key")) as db:
        old = db.apps
        pull = _pull(old, "example-org/Sample-App", 7)
        other = _pull(old, "example-org/sample-app", 8)
        events = old.get_model("runs", "AuditEvent").objects
        refused = {"action": "start_refused", "login": "example-dev"}
        named = events.create(**refused, repo="Example-Org/sample-app", number=7)
        unsaved = events.create(**refused, repo="example-org/sample-app", number=99)
        bare = events.create(**refused)

        new = db.to(("runs", "0003_auditevent_pull"))
        linked = dict(new.get_model("runs", "AuditEvent").objects.values_list("pk", "pull_id"))
        assert linked == {named.pk: pull.pk, unsaved.pk: None, bare.pk: None}
        assert other.pk not in linked.values()
