"""Migrations that move data, run for real: the database is taken back to the migration before,
rows are made the way that schema had them, and the migration is applied over them."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from autofill.models import Autofill
from reviews.models import AgenticReview
from runs.models import TestRun
from tests.autofill_helpers import person
from tests.follow_helpers import make_pull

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


def _run(apps, pull, user):
    return apps.get_model("runs", "TestRun").objects.create(
        requested_by=user,
        requested_login=user.username,
        project_key="trio",
        strategy_key="simulator",
        pull=pull,
        repo=pull.repo,
        number=pull.number,
        title=pull.title,
        head_sha_at_request=pull.head_sha,
        author_login=pull.author_login,
        role="root",
    )


BEFORE_REPOSITORIES = (("pulls", "0004_refresh_cooldown"), ("runs", "0003_auditevent_pull"))


def test_repositories_are_made_from_every_name_the_old_tables_hold():
    with at(*BEFORE_REPOSITORIES) as db:
        old = db.apps
        now = timezone.now()
        earlier = now - timedelta(hours=2)
        known = old.get_model("pulls", "KnownRepo").objects
        known.create(full_name="Example-Org/Sample-App", private=True, resolved_at=earlier)
        known.create(
            full_name="example-org/Sample-App",
            chain=["example-org/upstream"],
            ancestor="example-org/upstream",
            memberships=[{"project": "trio", "role": "other"}],
            fork=True,
            parent="example-org/upstream",
            resolved_at=now,
        )
        syncs = old.get_model("pulls", "RepoSync").objects
        syncs.create(repo="example-org/sample-app", etag='"new"', fetched_at=now, refreshed_at=now)
        syncs.create(repo="EXAMPLE-ORG/sample-app", etag='"old"', fetched_at=earlier)
        syncs.create(repo="example-org/never-read", last_error_at=now)
        listed = old.get_model("pulls", "ProjectRepo").objects
        for project, repo in [
            ("trio", "example-org/sample-app"),
            ("trio", "EXAMPLE-ORG/SAMPLE-APP"),  # the same one again, in another case
            ("loop", "example-org/sample-app"),
            ("loop", "example-org/other"),
        ]:
            listed.create(project=project, repo=repo, role="other", discovered_at=now)
        first = _pull(old, "example-org/sample-app", 1)
        twice = _pull(old, "Example-Org/Sample-App", 1, title="Saved again in another case")
        other = _pull(old, "example-org/other", 2)
        lonely = _pull(old, "example-org/lonely", 3)
        user = old.get_model("auth", "User").objects.create(username="example-dev")
        run_one, run_twice = _run(old, first, user), _run(old, twice, user)
        events = old.get_model("runs", "AuditEvent").objects
        event = events.create(action="start", login="example-dev", run=run_twice, pull=twice)

        new = db.to(*_latest())
        rows = {r.full_name: r for r in new.get_model("pulls", "Repository").objects.all()}
        # GitHub's spelling (fork resolution's latest) first; every name once, whatever its case
        assert sorted(rows) == [
            "example-org/Sample-App",
            "example-org/lonely",
            "example-org/never-read",
            "example-org/other",
        ]
        assert all(r.github_id is None for r in rows.values())  # learned at the next read
        app = rows["example-org/Sample-App"]
        assert (app.resolved_at, app.private, app.fork, app.parent) == (
            now,
            False,
            True,
            "example-org/upstream",
        )
        assert app.chain == ["example-org/upstream"] and app.readable
        assert app.memberships == [{"project": "trio", "role": "other"}]
        # the saved ETags go (0008), so that every list is read again for who is asked to review
        assert (app.etag, app.fetched_at, app.refreshed_at) == ("", now, now)
        never = rows["example-org/never-read"]
        assert (never.resolved_at, never.fetched_at, never.last_error_at) == (None, None, now)
        assert rows["example-org/lonely"].resolved_at is None

        pulls = new.get_model("pulls", "PullRequest").objects
        assert dict(pulls.values_list("pk", "repository_id")) == {
            first.pk: app.pk,
            other.pk: rows["example-org/other"].pk,
            lonely.pk: rows["example-org/lonely"].pk,
        }
        runs = new.get_model("runs", "TestRun").objects
        assert dict(runs.values_list("pk", "pull_id")) == {
            run_one.pk: first.pk,
            run_twice.pk: first.pk,  # the copy saved twice is kept once, with both runs
        }
        assert runs.get(pk=run_twice.pk).repo == "Example-Org/Sample-App"  # what was tested
        assert new.get_model("runs", "AuditEvent").objects.get(pk=event.pk).pull_id == first.pk
        projects = new.get_model("pulls", "ProjectRepo").objects
        assert sorted(projects.values_list("project", "repository__full_name")) == [
            ("loop", "example-org/Sample-App"),
            ("loop", "example-org/other"),
            ("trio", "example-org/Sample-App"),
        ]


def test_the_repository_migration_runs_on_an_empty_database_and_back():
    with at(*BEFORE_REPOSITORIES) as db:
        new = db.to(*_latest())
        assert not new.get_model("pulls", "Repository").objects.exists()
        old = db.to(*BEFORE_REPOSITORIES)
        assert not old.get_model("pulls", "KnownRepo").objects.exists()


def test_backwards_the_names_go_back_where_they_were():
    with at(*_latest()) as db:
        new = db.apps
        now = timezone.now()
        repositories = new.get_model("pulls", "Repository").objects
        row = repositories.create(
            full_name="example-org/sample-app", github_id=4242, resolved_at=now, etag='"e"'
        )
        other = repositories.create(full_name="example-org/other")
        pulls = []
        for repository in (row, other):  # the same number in two repositories
            pulls.append(
                new.get_model("pulls", "PullRequest").objects.create(
                    repository=repository,
                    number=5,
                    title="A change",
                    author_login="example-dev",
                    head_ref="change",
                    head_sha="a" * 40,
                    base_ref="main",
                    updated_at=now,
                    seen_at=now,
                )
            )
            new.get_model("pulls", "ProjectRepo").objects.create(
                project="trio", repository=repository, role="other", discovered_at=now
            )
        old = db.to(*BEFORE_REPOSITORIES)
        saved = old.get_model("pulls", "PullRequest").objects
        assert [saved.get(pk=p.pk).repo for p in pulls] == [
            "example-org/sample-app",
            "example-org/other",
        ]
        assert sorted(
            old.get_model("pulls", "ProjectRepo").objects.values_list("repo", flat=True)
        ) == [
            "example-org/other",
            "example-org/sample-app",
        ]
        assert old.get_model("pulls", "KnownRepo").objects.get().resolved_at == now
        assert old.get_model("pulls", "RepoSync").objects.get().etag == '"e"'


def test_the_first_administrator_is_added_by_a_migration(settings):
    settings.INITIAL_ADMIN = True
    with at(("accounts", "0001_initial")):
        pass  # leaving applies accounts.0002 again
    user = get_user_model().objects.get()
    assert (user.username, user.is_staff, user.is_superuser) == ("jwoglom", True, True)
    assert not user.has_usable_password()


def test_the_first_administrator_may_already_be_a_user(settings):
    settings.INITIAL_ADMIN = True
    with at(("accounts", "0001_initial")):
        get_user_model().objects.create(username="JWoglom")
    user = get_user_model().objects.get()
    assert (user.username, user.is_staff, user.is_superuser) == ("JWoglom", True, True)


def test_the_release_before_the_queue_can_still_add_sessions():
    """A deploy migrates before it switches the image, and a rollback switches only the image."""
    before = (("autofill", "0001_initial"), ("reviews", "0001_agentic_review"))
    with at(*before) as db:
        old = db.apps
        db.to(("autofill", "0002_queue"), ("reviews", "0002_queue"))
        shared = {
            "pull_id": make_pull().pk,
            "repo": "nightscout/Trio",
            "number": 9001,
            "head_sha": "a" * 40,
            "project_key": "trio",
            "requested_by_id": person().pk,
            "requested_login": "example-dev",
        }
        old.get_model("autofill", "Autofill").objects.create(
            **shared, strategy_key="simulator", role="root", form_repo="nightscout/Trio"
        )
        old.get_model("reviews", "AgenticReview").objects.create(**shared)
    for model in (Autofill, AgenticReview):
        row = model.objects.get()
        assert (row.attempts, row.lease_until, row.is_waiting) == (0, None, True)


def test_past_runs_get_a_public_id_of_their_own_and_no_status_line():
    with at(("runs", "0005_testrun_comment_posted"), ("reviews", "0002_queue")) as db:
        old = db.apps
        run = old.get_model("runs", "TestRun").objects
        review = old.get_model("reviews", "AgenticReview").objects
        shared = {"repo": "nightscout/Trio", "number": 9001, "project_key": "trio"}
        of_run = {
            **shared,
            "requested_by_id": person().pk,
            "requested_login": "example-dev",
            "strategy_key": "simulator",
            "pull_id": make_pull().pk,
            "title": "A change",
            "head_sha_at_request": "a" * 40,
            "author_login": "example-dev",
            "role": "root",
        }
        of_review = {**shared, "pull_id": of_run["pull_id"]}
        for _ in range(3):
            run.create(**of_run)
        for sha in "abc":
            review.create(**of_review, head_sha=sha * 40)
        db.to(("runs", "0006_public_runs"), ("reviews", "0003_public_runs"))
        # the image before this one adds rows until the deploy switches it
        run.create(**of_run)
        review.create(**of_review, head_sha="d" * 40)
    rows = [*TestRun.objects.all(), *AgenticReview.objects.all()]
    assert len({row.run_uuid for row in rows}) == 8
    assert all(re.fullmatch("[0-9a-f]{64}", row.run_uuid) for row in rows)
    assert {(row.status_line, row.public_url) for row in rows} == {("", "")}
