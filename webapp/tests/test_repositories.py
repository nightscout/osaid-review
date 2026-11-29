"""Repositories: one row each, keyed by GitHub's numeric id once GitHub has said it, found by any
name it has had, and never in an address by its id."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from github import PullPage
from github.fixtures import FixtureGateway
from pulls import membership, repositories, sync
from pulls.membership import Listings, is_through_ancestor
from pulls.models import ProjectRepo, PullRequest, Repository, RepositoryName
from registry import get_registry
from runs.models import AuditEvent, TestRun
from tests.follow_helpers import make_pull, make_run
from tests.pulls_helpers import (
    NO_LOOP_TEST,
    Spy,
    body,
    gateway_from,
    local_identities,
    shipped_data,
)

TRIO = "nightscout/Trio"
NOCTURNE = "nightscout/nocturne"
OMNIPOD = "loopandlearn/OmnipodKit"  # in Trio's and Loop's .gitmodules, with #9005 open
RENAMED = "loopandlearn/OmnipodKit-renamed"  # invented: what GitHub calls it after the rename
# The invented ids fixtures/github.toml gives them
TRIO_ID, NOCTURNE_ID, OMNIPOD_ID = 1000031, 1000033, 1000010


@pytest.fixture(autouse=True)
def _loop_without_a_strategy(use_registry):
    use_registry(NO_LOOP_TEST)


@pytest.fixture
def spy(db, use_gateway, clock):
    return use_gateway(Spy(gateway_from(shipped_data())))


def page(client, path="/"):
    response = client.get(path)
    assert response.status_code == 200, path
    html = body(response)
    assert "{#" not in html and "#}" not in html, path
    return html


def renamed_data() -> dict:
    """The shipped data after GitHub renamed OmnipodKit: the same repository (and id) under a new
    name, still answering to the old one, as GitHub redirects it."""
    data = shipped_data()
    [entry] = [e for e in data["public_repos"] if e["full_name"] == OMNIPOD]
    entry.update(full_name=RENAMED, former_names=[OMNIPOD])
    return data


def ids(*names: str) -> dict[str, int | None]:
    return {row.full_name: row.github_id for row in Repository.objects.filter(full_name__in=names)}


def test_the_fixture_ids_are_the_ones_this_file_expects():
    gateway = FixtureGateway.from_data(shipped_data(), local_identities())
    assert gateway.get_repo(TRIO).github_id == TRIO_ID
    assert gateway.get_repo(NOCTURNE).github_id == NOCTURNE_ID
    assert gateway.get_repo(OMNIPOD).github_id == OMNIPOD_ID
    every = [r.info.github_id for r in gateway._repos.values()]
    assert len(set(every)) == len(every)  # each one different


# ---------------------------------------------------------------- the rows the sync makes


def test_the_sync_makes_one_row_per_repository_with_the_id_github_gave(spy):
    sync.refresh([TRIO, "NIGHTSCOUT/trio", NOCTURNE])  # one repository named twice
    assert ids(TRIO, NOCTURNE) == {TRIO: TRIO_ID, NOCTURNE: NOCTURNE_ID}
    assert Repository.objects.count() == 2
    trio = Repository.objects.get(github_id=TRIO_ID)
    assert trio.fetched_at is not None and trio.etag
    pulls = PullRequest.objects.filter(state="open").order_by("number")
    assert [(p.repository_id, p.number) for p in pulls] == [
        (trio.pk, 9001),
        (trio.pk, 9002),
        (trio.pk, 9003),
        (Repository.objects.get(github_id=NOCTURNE_ID).pk, 9020),
    ]
    assert pulls[0].repo == TRIO and pulls[0].path == f"/pr/{TRIO}/9001/"


def test_a_row_made_before_its_id_was_known_learns_it_from_the_next_list(spy):
    row = repositories.for_name("nightscout/TRIO")  # as a config might write it
    assert row.github_id is None
    sync.refresh([TRIO])
    row.refresh_from_db()
    assert (row.github_id, row.full_name) == (TRIO_ID, TRIO)  # GitHub's id, and GitHub's case
    assert Repository.objects.count() == 1
    assert spy.count("list_open_pulls") == 1 and spy.count("get_repo") == 0  # no call to learn it


def test_the_row_facts_teach_the_id_when_the_list_is_not_modified(db, use_gateway, clock):
    gateway = use_gateway(Spy(FixtureGateway.from_data(shipped_data(), local_identities())))
    sync.refresh([TRIO])
    Repository.objects.update(github_id=None)  # as a row saved before ids were kept
    gateway.reset()
    sync.refresh([TRIO], force=True)  # the list answers "not modified"; the facts are read
    assert [c[0] for c in gateway.calls] == ["list_open_pulls", "row_facts"]
    assert ids(TRIO) == {TRIO: TRIO_ID}


def test_a_repository_read_teaches_its_id(spy):
    resolution = membership.resolve(NOCTURNE)
    assert resolution.members and spy.count("get_repo") == 1
    row = Repository.objects.get(full_name=NOCTURNE)
    assert row.github_id == NOCTURNE_ID and row.resolved_at is not None


def test_the_forks_query_teaches_the_ids_of_the_forks(local_client, spy):
    page(local_client, "/mine/")
    forks = dict(
        Repository.objects.filter(full_name__startswith="example-dev/").values_list(
            "full_name", "github_id"
        )
    )
    gateway = spy.inner
    assert forks == {name: gateway.get_repo(name).github_id for name in forks}
    assert forks and None not in forks.values()
    assert spy.count("get_repo") == 0  # the forks query said it all


# ---------------------------------------------------------------- one name, one row


def test_a_name_is_one_row_whatever_its_case(db):
    Repository.objects.create(full_name="Example-Org/Sample-App")
    with pytest.raises(IntegrityError), transaction.atomic():
        Repository.objects.create(full_name="example-org/sample-app")
    assert repositories.for_name("EXAMPLE-ORG/SAMPLE-APP").full_name == "Example-Org/Sample-App"
    assert Repository.objects.count() == 1
    RepositoryName.objects.create(
        repository=Repository.objects.get(), name="example-org/Old-Name", left_at=_now()
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        RepositoryName.objects.create(
            repository=Repository.objects.get(), name="EXAMPLE-ORG/old-name", left_at=_now()
        )


def test_two_rows_never_hold_one_id(db):
    with pytest.raises(IntegrityError), transaction.atomic():
        Repository.objects.create(full_name="example-org/a", github_id=5)
        Repository.objects.create(full_name="example-org/b", github_id=5)
    first = repositories.learn("example-org/a", 5)
    again = repositories.learn("example-org/b", 5)  # GitHub's name for it changed
    assert again.pk == first.pk and Repository.objects.count() == 1
    assert Repository.objects.get().full_name == "example-org/b"


def test_a_name_github_gave_to_another_repository_moves_to_it(db):
    old = repositories.learn("example-org/app", 5)
    make_pull("example-org/app", 1)
    new = repositories.learn("example-org/app", 7)  # 5 went elsewhere; 7 is called this now
    assert new.pk != old.pk and new.full_name == "example-org/app"
    old.refresh_from_db()
    assert old.full_name == f"example-org/app{repositories.PARKED}5"  # no address leads to it
    assert old.pulls.count() == 1  # its pull requests stay with it
    later = repositories.learn("example-org/app-moved", 5)  # GitHub names it again
    assert later.pk == old.pk and later.full_name == "example-org/app-moved"


def test_two_rows_found_to_be_one_repository_are_merged_with_everything_on_them(db):
    user = get_user_model().objects.create(username="example-dev")
    old_pull = make_pull("example-org/old-name", 1, title="Saved under the old name")
    new_pull = make_pull("example-org/new-name", 1, title="Saved under the new name")
    only_old = make_pull("example-org/old-name", 2)
    old_run, new_run = make_run(user, old_pull), make_run(user, new_pull)
    event = AuditEvent.objects.create(action="start", login="example-dev", pull=old_pull)
    old_row, new_row = old_pull.repository, new_pull.repository
    ProjectRepo.objects.create(
        project="trio", repository=old_row, role="other", discovered_at=_now()
    )
    # A list asked for under the old name comes back under the new one, with the id
    row = repositories.learn("example-org/new-name", 42, asked="example-org/old-name")
    assert row.pk == new_row.pk and row.github_id == 42
    assert Repository.objects.count() == 1
    assert list(row.names.values_list("name", flat=True)) == ["example-org/old-name"]
    assert sorted(row.pulls.values_list("number", flat=True)) == [1, 2]
    assert not PullRequest.objects.filter(pk=old_pull.pk).exists()
    assert set(TestRun.objects.values_list("pull_id", flat=True)) == {new_pull.pk}
    assert {old_run.pk, new_run.pk} == set(TestRun.objects.values_list("pk", flat=True))
    event.refresh_from_db()
    assert event.pull_id == new_pull.pk  # the audit trail follows the pull request
    assert PullRequest.objects.get(pk=only_old.pk).repository_id == row.pk
    assert ProjectRepo.objects.get().repository_id == row.pk
    assert repositories.named("Example-Org/Old-Name").pk == row.pk


# ---------------------------------------------------------------- renames and transfers


def test_a_renamed_repository_keeps_its_row_and_its_old_addresses_redirect(
    local_client, use_gateway, clock
):
    use_gateway(gateway_from(shipped_data()))
    page(local_client, "/")
    before = Repository.objects.get(full_name=OMNIPOD)
    pull = PullRequest.objects.get(repository=before, number=9005)
    assert before.github_id == OMNIPOD_ID
    user = get_user_model().objects.get(username="example-dev")
    run = make_run(user, pull, state="completed", conclusion="success")

    spy = use_gateway(Spy(gateway_from(renamed_data())))
    clock.advance(181)  # the lists are read again: GitHub answers under the new name
    html = page(local_client, "/")
    row = Repository.objects.get(github_id=OMNIPOD_ID)
    assert (row.pk, row.full_name) == (before.pk, RENAMED)
    assert list(row.names.values_list("name", flat=True)) == [OMNIPOD]
    assert PullRequest.objects.get(pk=pull.pk).repo == RENAMED  # the same row, renamed
    assert not Repository.objects.filter(full_name__iexact=OMNIPOD).exists()
    assert f'href="/pr/{RENAMED}/9005/?project=trio"' in html
    assert f"/pr/{OMNIPOD}/" not in html
    assert TestRun.objects.get(pk=run.pk).repo == OMNIPOD  # a run keeps what it tested
    # the filter names it as it is called now (from the page after the one that learned it)
    options = re.findall(r"<option\b[^>]*>", page(local_client, "/"))
    assert any(f'value="{RENAMED}"' in tag for tag in options)
    assert not any(f'value="{OMNIPOD}"' in tag for tag in options)

    # an old address goes to the same tab, with the same query, under the new name
    response = local_client.get(f"/pr/{OMNIPOD}/9005/checks/?project=trio")
    assert response.status_code == 302
    assert response["Location"] == f"/pr/{RENAMED}/9005/checks/?project=trio"
    response = local_client.get(f"/pr/{OMNIPOD.upper()}/9005/")
    assert (response.status_code, response["Location"]) == (302, f"/pr/{RENAMED}/9005/")
    assert local_client.get(f"/pr/{OMNIPOD}/9005/testing/").status_code == 302
    overview = page(local_client, f"/pr/{RENAMED}/9005/")
    assert RENAMED in overview and "Pod status wording" in overview
    assert page(local_client, f"/pr/{RENAMED}/9005/testing/?project=trio")
    for name in (OMNIPOD, RENAMED):  # the list narrowed to it, by either name
        narrowed = page(local_client, f"/?repo={name}")
        assert f"/pr/{RENAMED}/9005/" in narrowed and f"/pr/{TRIO}/" not in narrowed

    # read under its name now from here on: GitHub has nothing to redirect
    spy.reset()
    clock.advance(181)
    page(local_client, "/")
    listed = [c[1] for c in spy.calls if c[0] == "list_open_pulls"]
    assert RENAMED in listed and OMNIPOD not in listed


def test_the_pull_requests_own_read_can_tell_of_the_rename(local_client, use_gateway, clock):
    use_gateway(gateway_from(shipped_data()))
    page(local_client, f"/pr/{OMNIPOD}/9005/")
    use_gateway(gateway_from(renamed_data()))
    clock.advance(181)  # the saved copy is old: the page reads the pull request again
    html = page(local_client, f"/pr/{OMNIPOD}/9005/")
    assert Repository.objects.get(github_id=OMNIPOD_ID).full_name == RENAMED
    assert f'href="/pr/{RENAMED}/9005/commits/"' in html  # its tabs use the new name already
    response = local_client.get(f"/pr/{OMNIPOD}/9005/")
    assert response["Location"] == f"/pr/{RENAMED}/9005/"


def test_a_repository_the_config_names_by_its_old_name_still_belongs(db):
    registry = get_registry()
    trio = repositories.learn(TRIO, TRIO_ID)
    repositories.learn("nightscout/Trio-renamed", TRIO_ID)
    assert trio.pk == repositories.named(TRIO).pk
    listings = Listings(registry, {}, repositories.aliases())
    [root] = [m for m in listings.listing("nightscout/Trio-renamed") if m.project == "trio"]
    assert (root.role, root.counts_as) == ("root", TRIO)  # as the config names it
    assert not is_through_ancestor(root, "nightscout/Trio-renamed")  # not a fork of itself
    assert is_through_ancestor(root, "example-dev/Trio")
    assert listings.current(TRIO) == "nightscout/Trio-renamed"


def test_a_list_that_comes_back_empty_teaches_nothing(db):
    class Empty:
        def list_open_pulls(self, full_name, etag):
            return PullPage(pulls=[], etag='"empty"')

    sync.refresh(["example-org/quiet"], gateway=Empty())
    row = Repository.objects.get()
    assert (row.full_name, row.github_id, row.etag) == ("example-org/quiet", None, '"empty"')


# ---------------------------------------------------------------- never in an address


def test_no_page_puts_a_repositorys_id_in_a_link_or_a_form(local_client, use_gateway):
    from tests.follow_helpers import make_run as run_of

    use_gateway(gateway_from(shipped_data()))
    page(local_client, "/")
    page(local_client, "/mine/")
    known = {
        str(i)
        for i in Repository.objects.exclude(github_id=None).values_list("github_id", flat=True)
    }
    assert len(known) >= 5
    user = get_user_model().objects.get(username="example-dev")
    run = run_of(user, PullRequest.objects.get(number=9005), state="completed")
    paths = [
        "/",
        "/p/trio/",
        f"/?repo={OMNIPOD}",
        "/mine/",
        "/search/?q=pod",
        f"/pr/{OMNIPOD}/9005/",
        f"/pr/{OMNIPOD}/9005/commits/",
        f"/pr/{OMNIPOD}/9005/checks/",
        f"/pr/{OMNIPOD}/9005/files/",
        f"/pr/{OMNIPOD}/9005/testing/?project=trio",
        run.path,
        "/runs/",
    ]
    for path in paths:
        html = page(local_client, path)
        attributes = re.findall(r'(?:href|action|src|value|data-[\w-]+)="([^"]*)"', html)
        assert attributes, path
        for value in attributes:
            assert not known & set(re.findall(r"\d+", value)), (path, value)
        assert not known & set(re.findall(r"\b\d{7}\b", html)), path


def _now():
    from django.utils import timezone

    return timezone.now()
