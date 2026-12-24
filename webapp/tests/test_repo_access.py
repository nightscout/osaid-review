"""A repository someone cannot read on GitHub is not there for them (accounts.repo_access): not in
a list, a count, a search, a page (a 404, as for something that does not exist), a tab, the runs,
the API, the MCP tools or the admin, and neither is a project whose repository it is. Someone who
can read it sees everything as before.

The invented fixtures, in local mode: example-dev can read every private repository there,
another-example none. The private ones are example-org/private-kit (an extra repository of Trio
and Loop here) and Rockit's (its root among them, so Rockit is hidden whole)."""

import re

import pytest
from django.test import Client

from accounts import repo_access, repo_readers
from github import GitHubUnavailable
from github import gateway as visibility
from github.fixtures import Identity
from housekeeping import run as housekeeping
from housekeeping import state
from housekeeping.models import RepoReader
from pulls import background
from pulls.models import Repository
from registry.describe import applies_to_words
from runs.models import TestRun
from tests.autofill_helpers import make_autofill, person
from tests.conftest import make_gateway
from tests.follow_helpers import make_pull, make_run
from tests.pulls_helpers import (
    PRIVATE_FORKS_ON,
    Spy,
    body,
    discover,
    gateway_from,
    post,
    shipped_data,
    switch,
)
from tokens import issue
from tokens.models import READ

PRIVATE = "example-org/private-kit"
PRIVATE_TITLE = "Settings screen: tidy the row order"
PRIVATE_PR = f"/pr/{PRIVATE}/3/"
PUBLIC_PR = "/pr/jwoglom/TandemKit/9004/"
API = "/api/v1/"
READER, OUTSIDER = "example-dev", "another-example"


@pytest.fixture
def spy(local_mode, use_registry, use_gateway):
    """The invented GitHub with example-org/private-kit among Trio's and Loop's repositories, its
    open pull requests saved as the background sync saves them, every call recorded."""
    use_registry(PRIVATE_FORKS_ON)
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    assert background.run_once(force=True) == "synced"
    spy.reset()
    return spy


@pytest.fixture
def outsider(local_client, spy):
    """A browser signed in as another-example, who can read no private repository."""
    assert switch(local_client, OUTSIDER).status_code == 302
    return local_client


@pytest.fixture
def reader_checks(monkeypatch):
    """The names accounts.repo_readers asks GitHub about, as they are asked (the sign-in gate's own
    questions, accounts.access, are not among them)."""
    asked = []
    real = repo_readers._ask

    def counting(names, login, token, *workers):
        asked.extend(name.lower() for name in names)
        return real(names, login, token, *workers)

    monkeypatch.setattr(repo_readers, "_ask", counting)
    return asked


def asked_about(spy, name: str) -> int:
    return sum(1 for call in spy.calls if call[0] == "repo_permission" and call[1] == name)


def bearer(user) -> dict:
    _, secret = issue.make(user, "script", 30, READ)
    return {"HTTP_AUTHORIZATION": f"Bearer {secret}"}


# ---------------------------------------------------------------- lists and pages


def test_someone_who_can_read_it_sees_the_private_repository(local_client, spy):
    assert PRIVATE_TITLE in body(local_client.get("/p/trio/"))
    assert local_client.get(PRIVATE_PR).status_code == 200
    assert "Rockit" in body(local_client.get("/strategies/"))
    assert local_client.get("/p/rockit/").status_code == 200


@pytest.mark.parametrize("path", ["/", "/all/", "/p/trio/", "/p/loop/", "/mine/", "/runs/"])
def test_no_list_names_it(outsider, path):
    response = outsider.get(path)
    assert response.status_code == 200
    page = body(response)
    assert PRIVATE_TITLE not in page
    assert "private-kit" not in page
    assert "Nascence-Biomed" not in page


def test_its_pull_request_pages_are_not_found(outsider):
    for path in (
        PRIVATE_PR,
        PRIVATE_PR + "testing/",
        PRIVATE_PR + "files/",
        PRIVATE_PR + "commits/",
        f"/{PRIVATE}/pull/3",  # the GitHub-shaped address
        f"/{PRIVATE.upper()}/pull/3",
    ):
        response = outsider.get(path)
        assert response.status_code == 404, path
        assert PRIVATE_TITLE not in body(response)
    # a public one opens as before
    assert outsider.get(PUBLIC_PR).status_code == 200


def test_a_search_or_a_pasted_link_finds_nothing(outsider):
    for query in ("tidy the row order", "private-kit", f"https://github.com/{PRIVATE}/pull/3"):
        page = body(outsider.get("/search/", {"q": query}))
        assert PRIVATE_TITLE not in page
        assert f"/pr/{PRIVATE}/" not in page

    # the same answer as for a repository that does not exist
    def answer(name):
        page = body(outsider.get("/search/", {"q": f"https://github.com/{name}/pull/3"}))
        return re.sub(r'value="[^"]{40,}"', "", page.replace(name, "NAME"))

    assert answer(PRIVATE) == answer("example-org/nothing")


def test_a_project_whose_repository_it_is_is_not_there(outsider):
    assert outsider.get("/p/rockit/").status_code == 404
    for path in ("/", "/all/", "/strategies/", "/runs/"):
        page = body(outsider.get(path))
        assert ">Rockit<" not in page and "/p/rockit/" not in page, path


def test_the_strategies_page_does_not_name_it(outsider):
    page = body(outsider.get("/strategies/"))
    assert "private-kit" not in page
    assert "Nascence-Biomed" not in page


ONLY_PRIVATE = f"""
[projects.trio.strategies.kit-only]
label = "Kit check"
summary = "Opens the kit and looks around."
only_repos = ["{PRIVATE}"]
runs_on = "A cloud runner"
typical_minutes = [3, 6]
max_per_user = 5
driver = "fake"
result = "osaid_review_result"

[projects.trio.strategies.kit-and-tandemkit]
label = "Library check"
summary = "Builds the library and looks around."
only_repos = ["jwoglom/TandemKit", "{PRIVATE}"]
runs_on = "A cloud runner"
typical_minutes = [3, 6]
max_per_user = 5
driver = "fake"
result = "osaid_review_result"
"""


def test_the_strategies_page_names_no_repository_they_cannot_read(outsider, rf):
    request = rf.get("/")
    request.user = person(OUTSIDER)
    request.session = {}
    hidden = repo_access.RepoAccess(request).hidden_names()
    assert PRIVATE in hidden and "nascence-biomed/rockit" in hidden
    page = body(outsider.get("/strategies/")).lower()
    for name in hidden:
        assert name not in page, name


def test_a_strategy_only_for_repositories_they_cannot_read_is_not_shown(
    local_client, use_registry, use_gateway
):
    use_registry(PRIVATE_FORKS_ON + ONLY_PRIVATE)
    use_gateway(gateway_from(shipped_data()))
    discover()
    switch(local_client, OUTSIDER)
    page = body(local_client.get("/strategies/"))
    assert "Kit check" not in page  # only for the private repository: not there at all
    assert "Library check" in page  # also for a public one: shown, naming only that one
    assert "jwoglom/TandemKit" in page and "private-kit" not in page
    switch(local_client, READER)
    page = body(local_client.get("/strategies/"))
    assert "Kit check" in page and "private-kit" in page


def test_where_a_strategy_applies_leaves_out_what_they_cannot_read():
    class Scope:
        only_repos = ("example-org/a", "example-org/b")
        only_roles = ()

    class Where:
        name = "Demo"
        root = "example-org/demo"

    words = applies_to_words(Where, Scope, lambda name: name != "example-org/b")
    assert [p.repo for p in words if p.repo] == ["example-org/a"]


def test_the_tab_editor_does_not_offer_the_project(outsider):
    page = body(outsider.get("/tabs/"))
    assert "Rockit" not in page


# ---------------------------------------------------------------- runs, autofills, reviews


def test_its_runs_are_not_listed_and_their_pages_are_not_found(outsider, spy):
    run = make_run(person(READER), make_pull(PRIVATE, 3, title=PRIVATE_TITLE))
    public = make_run(person(READER), make_pull("jwoglom/TandemKit", 9004))
    listed = body(outsider.get("/runs/"))
    assert f"/runs/{run.pk}/" not in listed and f"/runs/{public.pk}/" in listed
    for path in (f"/runs/{run.pk}/", f"/runs/{run.pk}/status.json", f"/runs/{run.pk}/report"):
        assert outsider.get(path).status_code == 404, path
    assert post(outsider, f"/runs/{run.pk}/cancel/").status_code == 404
    assert TestRun.objects.get(pk=run.pk).state == "queued"  # not cancelled
    assert outsider.get(f"/runs/{public.pk}/").status_code == 200


def test_runs_of_a_hidden_project_are_not_listed(outsider):
    run = make_run(person(READER), make_pull("Nascence-Biomed/rockit-interfaces", 5))
    TestRun.objects.filter(pk=run.pk).update(project_key="rockit")
    assert f"/runs/{run.pk}/" not in body(outsider.get("/runs/"))
    assert outsider.get(f"/runs/{run.pk}/").status_code == 404
    page = body(outsider.get("/runs/"))
    assert 'value="rockit' not in page  # not offered as a filter
    assert f"/runs/{run.pk}/" not in body(outsider.get("/runs/", {"project": "rockit"}))


def test_a_test_whose_words_name_it_is_not_offered_and_its_runs_are_not_there(outsider):
    # UnifiedAID's Rockit test builds a change into Rockit's private superproject, and says so
    run = make_run(
        person(READER),
        make_pull("open-source-aid/adapter-trio", 12),
        project_key="unifiedaid",
        strategy_key="rockit-e2e",
    )
    for path in ("/strategies/", "/runs/", "/p/unifiedaid/"):
        assert "Rockit emulator test" not in body(outsider.get(path)), path
    assert f"/runs/{run.pk}/" not in body(outsider.get("/runs/"))
    assert outsider.get(f"/runs/{run.pk}/").status_code == 404
    switch(outsider, READER)
    assert "Rockit emulator test" in body(outsider.get("/strategies/"))
    assert outsider.get(f"/runs/{run.pk}/").status_code == 200


def test_an_autofill_of_it_is_not_found(outsider):
    autofill = make_autofill(repo=PRIVATE, number=3, head_sha="a" * 40)
    response = outsider.get(f"{PRIVATE_PR}testing/autofill/{autofill.pk}/")
    assert response.status_code == 404


def test_a_review_of_it_is_not_found(outsider):
    from reviews.models import AgenticReview

    pull = make_pull(PRIVATE, 3, head_sha="c" * 40, title=PRIVATE_TITLE)
    review = AgenticReview.objects.create(
        pull=pull,
        repo=PRIVATE,
        number=3,
        head_sha="c" * 40,
        project_key="trio",
        requested_by=person(READER),
        requested_login=READER,
        backend="fake",
        model="stand-in",
    )
    assert outsider.get(f"{PRIVATE_PR}review/{review.pk}/record.md").status_code == 404


# ---------------------------------------------------------------- the API and the MCP tools


def test_the_api_leaves_it_out(spy, django_user_model):
    make_run(person(READER), make_pull(PRIVATE, 3, title=PRIVATE_TITLE))
    make_autofill(repo=PRIVATE, number=3, head_sha="b" * 40)
    client = Client(HTTP_HOST="localhost")
    auth = bearer(person(OUTSIDER))
    for path in ("pulls/", "pulls/?scope=all", "runs/", "autofills/", "projects/", "me/"):
        response = client.get(API + path, **auth)
        assert response.status_code == 200, (path, response.content)
        text = response.content.decode()
        assert "private-kit" not in text and PRIVATE_TITLE not in text, path
        assert "rockit" not in text.lower(), path
    assert client.get(API + "projects/rockit/", **auth).status_code == 404
    # the reader's token sees it
    reader = bearer(person(READER))
    assert "private-kit" in client.get(API + "runs/", **reader).content.decode()


def test_a_tokens_requests_ask_github_nothing(spy, reader_checks):
    client = Client(HTTP_HOST="localhost")
    user = person(OUTSIDER)
    auth = bearer(user)
    repo_readers.refresh(OUTSIDER, signing_in=True)  # as their sign-in would
    assert RepoReader.objects.get(login=OUTSIDER, repo=PRIVATE).allowed is False
    client.get(API + "runs/", **auth)  # (local mode also signs its browser person in, once)
    reader_checks.clear()
    for _ in range(3):
        assert client.get(API + "runs/", **auth).status_code == 200
    assert reader_checks == []


def test_the_mcp_tools_leave_it_out(spy):
    from tests.test_mcp import Mcp, data
    from tokens.models import OAuthClient
    from tokens.oauth import _issue_pair

    run = make_run(person(READER), make_pull(PRIVATE, 3, title=PRIVATE_TITLE))
    client = OAuthClient.objects.create(client_id="https://agent.example/", name="Agent")
    tokens = _issue_pair(person(OUTSIDER), client, "http://localhost/mcp", READ, "grant")
    mcp = Mcp(tokens["access_token"])
    mcp.http = Client(HTTP_HOST="localhost")
    for tool, arguments in (
        ("list_runs", {}),
        ("list_pull_requests", {"scope": "all"}),
        ("list_projects", {}),
        ("whoami", {}),
    ):
        text = str(data(mcp.call(tool, **arguments)))
        assert "private-kit" not in text and PRIVATE_TITLE not in text, tool
        assert "rockit" not in text.lower(), tool
    assert mcp.call("get_run", id=run.pk)["isError"]
    assert mcp.call("get_project", key="rockit")["isError"]


# ---------------------------------------------------------------- the admin


@pytest.fixture
def admin_without_access(client, use_gateway, django_user_model):
    """A superuser whom GitHub lets read no private repository."""
    use_gateway(make_gateway(boss=Identity(teams={"nightscout/trio-codeowners"})))
    user = django_user_model.objects.create_superuser("boss")
    client.force_login(user)
    return client


def test_the_admin_leaves_out_what_its_administrator_cannot_read(admin_without_access):
    hidden = make_run(person("someone"), make_pull(PRIVATE, 3, title=PRIVATE_TITLE))
    shown = make_run(person("someone"), make_pull("jwoglom/TandemKit", 9004))
    listed = body(admin_without_access.get("/admin/runs/testrun/"))
    assert f"/admin/runs/testrun/{shown.pk}/" in listed
    assert f"/admin/runs/testrun/{hidden.pk}/" not in listed
    assert admin_without_access.get(f"/admin/runs/testrun/{hidden.pk}/change/").status_code in (
        302,
        404,
    )
    assert PRIVATE not in body(admin_without_access.get("/admin/pulls/repository/"))
    # nor does a filter list it
    assert PRIVATE not in body(admin_without_access.get("/admin/pulls/pullrequest/"))


def test_the_admin_pages_that_name_every_repository_are_closed_to_them(admin_without_access):
    for path in ("/admin/housekeeping/fact/", "/admin/admin/logentry/"):
        assert admin_without_access.get(path).status_code == 403, path


# ---------------------------------------------------------------- how access is decided


def test_github_is_asked_at_sign_in_and_by_housekeeping_never_by_a_page(
    outsider, spy, reader_checks
):
    reader_checks.clear()
    switch(outsider, READER)
    switch(outsider, OUTSIDER)
    outsider.get("/")  # (local mode signs the chosen person in on the next request)
    assert reader_checks.count(PRIVATE) >= 2  # at each sign-in
    assert RepoReader.objects.get(login=OUTSIDER, repo=PRIVATE).allowed is False
    assert RepoReader.objects.get(login=READER, repo=PRIVATE).allowed is True
    reader_checks.clear()
    for path in ("/p/trio/", "/runs/", "/", "/all/", "/strategies/", PRIVATE_PR):
        outsider.get(path)
    assert reader_checks == []
    housekeeping.run(only=["repo_readers"])
    assert reader_checks.count(PRIVATE) >= 2  # again, for everyone who has signed in


def test_housekeeping_works_out_what_to_check_once_for_everyone(
    outsider, spy, reader_checks, monkeypatch
):
    switch(outsider, READER)
    switch(outsider, OUTSIDER)
    outsider.get("/")  # both have signed in now
    worked_out = []
    real = repo_readers._to_check

    def counting(signing_in):
        worked_out.append(signing_in)
        return real(signing_in)

    monkeypatch.setattr(repo_readers, "_to_check", counting)
    reader_checks.clear()
    housekeeping.run(only=["repo_readers"])
    assert worked_out == [False]  # once for the run, not once per person
    assert reader_checks.count(PRIVATE) >= 2  # and still asked for each of them


def test_access_given_on_github_shows_it_after_the_next_housekeeping_run(outsider, spy):
    assert PRIVATE_TITLE not in body(outsider.get("/p/trio/"))
    spy.inner.identities[OUTSIDER].permissions[PRIVATE] = "read"
    assert PRIVATE_TITLE not in body(outsider.get("/p/trio/"))  # not asked by a page
    housekeeping.run(only=["repo_readers"])
    assert PRIVATE_TITLE in body(outsider.get("/p/trio/"))
    assert outsider.get(PRIVATE_PR).status_code == 200


def test_a_repository_found_since_the_last_check_is_checked_by_its_own_page_once(
    local_client, spy, reader_checks
):
    local_client.get("/")  # signs the reader in
    # their answer for the repository is gone, as for one found since their last check
    RepoReader.objects.filter(repo=PRIVATE).delete()
    reader_checks.clear()
    assert PRIVATE_TITLE not in body(local_client.get("/p/trio/"))  # a list does not check
    assert reader_checks == []
    assert local_client.get(PRIVATE_PR).status_code == 200  # its own page checks it, once
    assert reader_checks == [PRIVATE]
    assert PRIVATE_TITLE in body(local_client.get("/p/trio/"))
    assert reader_checks == [PRIVATE]


def test_an_answer_github_cannot_give_hides_it_and_is_not_kept(rf, db, use_gateway):
    class Down:
        def visibility(self, name):
            return visibility.UNKNOWN

        def repo_permission(self, *args):
            raise GitHubUnavailable("down")

    use_gateway(Down())
    request = rf.get("/")
    request.user = person(READER)
    request.session = {}
    viewer = repo_access.RepoAccess(request)
    assert viewer.can_see(PRIVATE) is False
    assert not RepoReader.objects.exists()


def test_a_no_without_the_persons_token_is_kept_only_where_the_app_can_say(rf, db, use_gateway):
    gw = use_gateway(make_gateway(**{OUTSIDER: Identity()}))
    assert repo_readers.check_one(OUTSIDER, PRIVATE, None) is False
    assert RepoReader.objects.get().allowed is False
    RepoReader.objects.all().delete()

    gw.answers_permission = lambda name: False
    assert repo_readers.check_one(OUTSIDER, PRIVATE, None) is None
    assert not RepoReader.objects.exists()
    assert repo_readers.check_one(OUTSIDER, PRIVATE, "ghu_own") is False


def test_a_different_person_is_never_served_the_last_ones_answers(rf, db, use_gateway):
    use_gateway(make_gateway(**{READER: Identity(permissions={PRIVATE: "read"})}))
    request = rf.get("/")
    request.user = person(READER)
    request.session = {}
    assert repo_access.RepoAccess(request).can_see(PRIVATE)
    request.user = person(OUTSIDER)
    assert not repo_access.RepoAccess(request).can_see(PRIVATE)


def test_nobody_signed_in_sees_only_public_repositories(rf, db, use_gateway):
    use_gateway(make_gateway())
    request = rf.get("/")
    viewer = repo_access.RepoAccess(request)
    assert viewer.can_see("nightscout/Trio")
    assert not viewer.can_see(PRIVATE)
    assert not viewer.can_see("Nascence-Biomed/rockit")
    assert {p.key for p in viewer.visible_projects()} >= {"trio", "loop"}
    assert "rockit" not in {p.key for p in viewer.visible_projects()}


def test_work_nobody_asked_for_sees_everything(db, use_gateway):
    use_gateway(make_gateway())
    assert repo_access.current() is repo_access.NOBODY
    assert repo_access.current().can_see(PRIVATE)
    assert repo_access.current().hidden_names() == frozenset()


def test_a_saved_row_that_is_private_is_not_taken_as_public(rf, db, use_gateway):
    class Unsure:
        def visibility(self, name):
            return visibility.UNKNOWN

        def repo_permission(self, *args):
            return "none"

    use_gateway(Unsure())
    Repository.objects.create(full_name="o/secret", private=True)
    Repository.objects.create(full_name="o/unresolved")  # never read: not known to be public
    viewer = repo_access.RepoAccess(rf.get("/"))
    assert not viewer.can_see("o/secret")
    assert not viewer.can_see("o/unresolved")


# ---------------------------------------------------------------- what the gateways say


def test_the_fixture_gateway_says_what_live_github_would():
    gateway = make_gateway()
    assert gateway.visibility("nightscout/Trio") == visibility.PUBLIC
    assert gateway.visibility(PRIVATE) == visibility.PRIVATE
    # unlisted: in an organisation the app is installed in, unknown; elsewhere, public (the app
    # reads it with a token for public repositories only)
    assert gateway.visibility("nightscout/nothing") == visibility.UNKNOWN
    assert gateway.visibility("elsewhere/anything") == visibility.PUBLIC


def test_a_private_fork_has_its_parents_people():
    gateway = make_gateway(reader=Identity(permissions={PRIVATE: "read"}))
    assert gateway.repo_permission("sample-contributor/private-kit", "reader", None) == "read"
    assert gateway.repo_permission("sample-contributor/private-kit", "nobody", None) == "none"


def test_housekeeping_keeps_which_installed_repositories_are_private(db):
    state.save_repo_privacy("nightscout", {"nightscout/secret": True, "nightscout/open": False})
    assert state.repo_privacy("nightscout", "Nightscout/Secret") == state.PRIVATE
    assert state.repo_privacy("nightscout", "nightscout/open") == state.PUBLIC
    assert state.repo_privacy("nightscout", "nightscout/other") == state.UNKNOWN
    with state.using(state.snapshot()):
        assert state.repo_privacy("nightscout", "nightscout/secret") == state.PRIVATE
