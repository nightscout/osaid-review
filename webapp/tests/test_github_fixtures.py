"""The fixture gateway: invented data, no network, GitHub's answers in GitHub's shapes."""

import re

import pytest
from django.core.exceptions import ImproperlyConfigured

import github
from github import CannotCheck, GitHubUnavailable, NotFound, get_gateway
from github.fixtures import FixtureGateway, Identity, simulate_outage
from github.gateway import at_least, normalise_permission
from tests.conftest import SHIPPED_FIXTURES, make_gateway


@pytest.fixture
def gw() -> FixtureGateway:
    return make_gateway(
        **{
            "example-dev": Identity(teams={"nightscout/trio-codeowners"}),
            "another-example": Identity(permissions={"LoopKit/LoopWorkspace": "write"}),
        }
    )


def urls(text: str) -> list[str]:
    return re.findall(r"url = (\S+)", text)


def test_a_repository_comes_back_in_githubs_case(gw):
    repo = gw.get_repo("NIGHTSCOUT/trio")
    assert repo.full_name == "nightscout/Trio"
    assert (repo.private, repo.fork, repo.parent, repo.default_branch) == (
        False,
        False,
        None,
        "main",
    )
    assert repo.owner == "nightscout"
    assert repo.html_url == "https://github.com/nightscout/Trio"


def test_a_fork_names_its_parent(gw):
    fork = gw.get_repo("loopandlearn/LoopKit")
    assert (fork.fork, fork.parent) == (True, "LoopKit/LoopKit")
    assert gw.get_repo("example-dev/Trio").parent == "nightscout/Trio"


def test_an_unknown_repository_and_a_private_one_look_the_same(gw):
    with pytest.raises(NotFound):
        gw.get_repo("nobody/nothing")
    with pytest.raises(NotFound):  # private, osaid-review not installed
        gw.get_repo("example-dev/private-kit")
    assert gw.get_repo("example-org/private-kit").private  # private, installed
    assert not gw.get_repo("jwoglom/TandemKit").private  # a real repository: public
    with pytest.raises(NotFound):
        gw.list_open_pulls("example-dev/private-kit", None)
    with pytest.raises(NotFound):
        gw.read_file("example-dev/private-kit", ".gitmodules", "main")


def test_gitmodules_of_the_first_project_lists_its_repositories(gw):
    found = urls(gw.read_file("nightscout/trio", ".gitmodules", "dev"))
    assert len(found) == 16
    assert sum(u.startswith("https://github.com/loopandlearn/") for u in found) == 15
    assert "https://github.com/nightscout/SyaiKit.git" in found
    assert any(u.endswith(".git") for u in found) and any(not u.endswith(".git") for u in found)
    assert "https://github.com/loopandlearn/LoopKit" in found
    # Every one of them is a repository the fixtures know
    for url in found:
        assert gw.get_repo(url.removeprefix("https://github.com/").removesuffix(".git"))


def test_gitmodules_of_the_second_project_and_the_absent_ones(gw):
    found = urls(gw.read_file("LoopKit/LoopWorkspace", ".gitmodules", "dev"))
    assert "https://github.com/LoopKit/Loop.git" in found
    assert "https://github.com/loopandlearn/OmnipodKit" in found
    assert gw.read_file("nightscout/Trio", ".gitmodules", "no-such-ref") is None
    assert gw.read_file("nightscout/nocturne", ".gitmodules", "main") is None
    assert gw.read_file("nightscout/Trio", "README.md", "dev") is None


def test_open_pull_requests_are_the_designs_examples(gw):
    page = gw.list_open_pulls("nightscout/Trio", None)
    assert [p.number for p in page.pulls] == [9001, 9002, 9003]  # newest update first
    first, second, third = page.pulls
    assert first.title == "Show override name on the Live Activity"
    assert (first.author_login, first.head_repo, first.base_ref) == (
        "example-dev",
        "nightscout/Trio",
        "dev",
    )
    assert second.head_repo == "sample-contributor/Trio"
    assert second.author_association == "FIRST_TIME_CONTRIBUTOR"
    assert third.draft and not first.draft
    assert all(p.updated_at.tzinfo is not None and p.state == "open" for p in page.pulls)
    assert first.html_url == "https://github.com/nightscout/Trio/pull/9001"

    tandem = gw.get_pull("jwoglom/TandemKit", 9004)
    assert (tandem.head_ref, tandem.base_ref) == ("last-contact-row", "main")
    for repo, number in (
        ("loopandlearn/OmnipodKit", 9005),
        ("LoopKit/Loop", 9010),
        ("nightscout/nocturne", 9020),
        ("example-dev/Trio", 12),
        ("example-dev/nocturne", 3),
        ("sample-contributor/private-kit", 7),
        ("example-org/private-kit", 3),
    ):
        assert gw.get_pull(repo, number).state == "open"
    assert gw.get_pull("nightscout/nocturne", 9020).head_repo == "sample-contributor/nocturne"


def test_a_closed_pull_request_is_not_listed_but_can_be_read(gw):
    closed = gw.get_pull("nightscout/Trio", 8990)
    assert (closed.state, closed.merged) == ("closed", True)
    assert 8990 not in [p.number for p in gw.list_open_pulls("nightscout/Trio", None).pulls]
    with pytest.raises(NotFound):
        gw.get_pull("nightscout/Trio", 1)


def test_the_etag_says_not_modified(gw):
    first = gw.list_open_pulls("nightscout/Trio", None)
    again = gw.list_open_pulls("nightscout/Trio", first.etag)
    assert again.pulls is None
    assert again.etag == first.etag
    assert gw.list_open_pulls("nightscout/Trio", '"stale"').pulls is not None


def test_pull_request_text_is_plain_interface_talk():
    text = SHIPPED_FIXTURES.read_text()
    assert not re.search(r"\d+\s*(mg|mmol|units?)\b", text, re.IGNORECASE)


def test_forks_of_the_first_local_user(gw):
    names = {r.full_name for r in gw.user_forks("example-dev", None)}
    assert {"example-dev/Trio", "example-dev/nocturne"} <= names
    assert "example-dev/private-kit" not in names  # private, not installed
    assert len(names) == 2 + 4  # and four forks of things in no project
    assert all(gw.get_repo(n).fork for n in names)


def test_a_private_fork_is_listed_where_the_app_is_installed(gw):
    names = {r.full_name for r in gw.user_forks("sample-contributor", None)}
    assert "sample-contributor/private-kit" in names
    assert gw.get_repo("sample-contributor/private-kit").private
    assert gw.user_forks("no-access-example", None) == []


def test_team_membership_needs_the_installation(gw):
    assert gw.team_membership("nightscout", "trio-codeowners", "example-dev") is True
    assert gw.team_membership("Nightscout", "Trio-Codeowners", "EXAMPLE-DEV") is True
    assert gw.team_membership("nightscout", "trio-codeowners", "another-example") is False
    assert gw.team_membership("nightscout", "trio-codeowners", "stranger") is False
    with pytest.raises(CannotCheck) as raised:
        gw.team_membership("LoopKit", "maintainers", "example-dev")
    assert "not installed in LoopKit" in raised.value.reason


def test_permissions_and_the_owner_rule(gw):
    assert gw.repo_permission("LoopKit/LoopWorkspace", "another-example", None) == "write"
    assert gw.repo_permission("loopkit/loopworkspace", "ANOTHER-EXAMPLE", None) == "write"
    assert gw.repo_permission("LoopKit/LoopWorkspace", "example-dev", None) == "none"
    # Everyone administers what they own: why a fork must never decide anything
    assert gw.repo_permission("example-dev/Trio", "example-dev", None) == "admin"
    assert gw.repo_permission("nightscout/Trio", "example-dev", None) == "none"


def test_permission_words_are_normalised():
    assert [normalise_permission(w) for w in ("pull", "push", "admin", "weird", None)] == [
        "read",
        "write",
        "admin",
        "none",
        "none",
    ]
    assert at_least("push", "write") and not at_least("pull", "write")
    assert not at_least("triage", "write")
    assert at_least("maintain", "write") and at_least("admin", "maintain")


def test_an_outage_makes_every_call_fail(gw):
    calls = (
        lambda: gw.get_repo("nightscout/Trio"),
        lambda: gw.read_file("nightscout/Trio", ".gitmodules", "dev"),
        lambda: gw.list_open_pulls("nightscout/Trio", None),
        lambda: gw.get_pull("nightscout/Trio", 9001),
        lambda: gw.user_forks("example-dev", None),
        lambda: gw.team_membership("nightscout", "trio-codeowners", "example-dev"),
        lambda: gw.repo_permission("nightscout/Trio", "example-dev", None),
    )
    for call in calls:
        call()
    simulate_outage(True)
    for call in calls:
        with pytest.raises(GitHubUnavailable):
            call()
    simulate_outage(False)
    for call in calls:
        call()


def test_the_outage_survives_a_new_gateway(gw):
    simulate_outage(True)
    with pytest.raises(GitHubUnavailable):
        make_gateway().get_repo("nightscout/Trio")


def test_a_bad_identity_is_refused():
    with pytest.raises(ImproperlyConfigured):
        Identity(permissions={"a/b": "owner"})


def test_the_gateway_is_the_fixtures_locally_and_the_live_one_elsewhere(local_mode, settings):
    from github.live import LiveGateway

    assert isinstance(get_gateway(), FixtureGateway)
    assert get_gateway() is get_gateway()
    settings.LOCAL_MODE = None
    assert isinstance(get_gateway(), LiveGateway)


def test_use_gateway_puts_the_old_one_back(use_gateway, settings):
    settings.LOCAL_MODE = None
    mine = make_gateway()
    use_gateway(mine)
    assert get_gateway() is mine
    github.set_gateway(None)
    assert get_gateway() is not mine
