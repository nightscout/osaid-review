"""Which repositories a project covers: the config, and what housekeeping last read from
.gitmodules (discovery.refresh), which is all a page ever reads."""

from github import GitHubUnavailable
from github.fixtures import simulate_outage
from pulls import discovery
from pulls.models import ProjectRepo
from registry import get_registry
from registry.testing import CONNECTIONS
from tests.pulls_helpers import Spy, shipped_gateway

ODD = """
[submodule "a"]
	path = a
	url = https://github.com/Owner/Name.git
[submodule "b"]
	url = http://github.com/owner/other/
[submodule "c"]
	url = https://GitHub.com/OWNER/NAME
[submodule "d"]
	url = https://gitlab.com/x/y
[submodule "e"]
	url = ../relative.git
[submodule "f"]
	url = https://github.com.example.org/x/y
[submodule "g"]
	url = git@github.com:ssh-owner/ssh-repo.git
[submodule "h"]
	url = https://github.com/onlyowner
[submodule "i"]
	url = https://github.com/owner/name/tree/main
[submodule "j"]
	url=https://github.com/tight/spacing.git/
# url = https://github.com/commented/out
[submodule "k"]
	url = "https://github.com/quoted/name"
"""


def test_gitmodules_urls_are_read_leniently_and_strictly():
    assert discovery.parse_gitmodules(ODD) == [
        "Owner/Name",
        "owner/other",
        "ssh-owner/ssh-repo",
        "tight/spacing",
        "quoted/name",
    ]


def test_a_repository_url_that_is_not_one():
    for url in (
        "https://github.com/",
        "https://github.com/a",
        "https://github.com/a/b/c",
        "https://evil.example/github.com/a/b",
        "ftp://github.com/a/b",
        "https://github.com/../b",
        "",
    ):
        assert discovery.github_repo(url) is None, url


def test_the_shipped_projects_discover_their_submodules(db, gateway):
    registry = get_registry()
    for project in registry.projects:
        discovery.refresh(project)  # housekeeping
    trio = discovery.project_repos(registry.project("trio"))
    names = [e.repo for e in trio]
    assert names[0] == "nightscout/Trio"
    assert trio[0].role == "root"
    assert {e.role for e in trio[1:]} == {"other"}
    assert names[1:] == sorted(names[1:], key=str.lower)
    assert "jwoglom/TandemKit" in names  # an extra repository
    assert "loopandlearn/LoopKit" in names  # named by the root's .gitmodules
    assert "loopandlearn/OmnipodKit" in names
    assert len(names) == 18
    loop = [e.repo for e in discovery.project_repos(registry.project("loop"))]
    assert loop[0] == "LoopKit/LoopWorkspace"
    assert "LoopKit/Loop" in loop and "jwoglom/TandemKit" in loop
    # one repository, listed by two projects, with a role in each
    assert registry.project("trio").role_of("jwoglom/TandemKit") == "other"
    assert registry.project("loop").role_of("JWOGLOM/tandemkit") == "other"
    assert registry.project("trio").role_of("nightscout/trio") == "root"


def test_a_project_that_discovers_nothing_asks_nothing(db, use_gateway):
    spy = use_gateway(Spy(shipped_gateway()))
    nocturne = get_registry().project("nocturne")
    assert [(e.repo, e.role) for e in discovery.project_repos(nocturne)] == [
        ("nightscout/nocturne", "root")
    ]
    assert spy.calls == []


def test_a_page_reads_what_housekeeping_saved_and_never_gitmodules(db, use_gateway, clock):
    spy = use_gateway(Spy(shipped_gateway()))
    trio = get_registry().project("trio")
    assert discovery.discovered_repos(trio) == ()  # before the first run: none, and not asked
    assert spy.count("read_file") == 0
    first = discovery.refresh(trio)
    assert spy.calls[0] == ("read_file", "nightscout/Trio", ".gitmodules", "dev")
    clock.advance(30 * 24 * 3600)  # however old
    assert discovery.discovered_repos(trio) == first
    assert spy.count("read_file") == 1
    # What is saved: the root and the extra repository from the config, the rest from the file
    rows = ProjectRepo.objects.filter(project="trio")
    assert {r.repository.full_name for r in rows if r.source == "config"} == {
        "nightscout/Trio",
        "jwoglom/TandemKit",
    }
    assert rows.get(repository__full_name="nightscout/Trio").role == "root"
    assert rows.get(repository__full_name="jwoglom/TandemKit").role == "other"
    assert rows.filter(source="gitmodules").count() == len(first) == 16


def test_a_changed_config_is_used_at_once_for_what_it_names(db, use_gateway, use_registry):
    use_gateway(shipped_gateway())
    discovery.refresh(get_registry().project("trio"))
    use_registry(
        CONNECTIONS
        + """
[projects.trio]
name = "Trio"
access = []
root = "nightscout/Trio"
base_branch = "dev"
discover = "gitmodules"
extra_repos = ["jwoglom/TandemKit", "example-org/another"]
"""
    )
    trio = get_registry().project("trio")
    names = [e.repo for e in discovery.project_repos(trio)]
    assert "example-org/another" in names  # the config, now
    assert "loopandlearn/OmnipodKit" in names  # .gitmodules, as last saved


def test_an_outage_keeps_the_saved_list(db, use_gateway):
    use_gateway(shipped_gateway())
    trio = get_registry().project("trio")
    first = discovery.refresh(trio)
    simulate_outage(True)
    try:
        discovery.refresh(trio)
    except GitHubUnavailable:
        pass
    else:
        raise AssertionError("an outage is GitHubUnavailable")
    assert discovery.discovered_repos(trio) == first
    # with nothing saved there is nothing to show but the config
    ProjectRepo.objects.all().delete()
    assert discovery.discovered_repos(trio) == ()
    assert [e.repo for e in discovery.project_repos(trio)] == [
        "nightscout/Trio",
        "jwoglom/TandemKit",
    ]


def test_an_unreadable_root_discovers_nothing(db, use_gateway, use_registry):
    use_gateway(Spy(shipped_gateway()))
    use_registry(
        CONNECTIONS
        + """
[projects.hidden]
name = "Hidden"
access = []
root = "example-dev/TandemKit"
base_branch = "main"
discover = "gitmodules"
"""
    )
    hidden = get_registry().project("hidden")
    assert discovery.refresh(hidden) == ()
    assert discovery.discovered_repos(hidden) == ()


def test_the_root_and_a_repeat_are_listed_once(db, use_gateway, use_registry):
    use_gateway(shipped_gateway())
    registry = use_registry(
        CONNECTIONS
        + """
[projects.dup]
name = "Dup"
access = []
root = "nightscout/Trio"
base_branch = "dev"
discover = "gitmodules"
extra_repos = ["NIGHTSCOUT/trio", "jwoglom/TandemKit", "jwoglom/tandemkit"]
"""
    )
    names = [e.repo for e in discovery.project_repos(registry.project("dup"))]
    assert names.count("nightscout/Trio") == 1
    assert [n.lower() for n in names].count("jwoglom/tandemkit") == 1
