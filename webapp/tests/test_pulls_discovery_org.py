"""`discover = "org"`: a project covers every repository of its root's owner, as housekeeping
last listed it (discovery.refresh), archived ones left out. Rockit, the shipped project that
uses it, and invented organisations. The invented fixtures only; nothing reaches GitHub."""

import pytest

from github import GitHubUnavailable
from github.fixtures import simulate_outage
from pulls import discovery
from pulls.models import ProjectRepo
from registry import get_registry
from registry.testing import CONNECTIONS
from tests.pulls_helpers import Spy, gateway_from, shipped_gateway

pytestmark = pytest.mark.django_db

ORG_PROJECT = (
    CONNECTIONS
    + """
[projects.whole]
name = "Whole"
access = [{ permission = "write" }]
root = "example-org/app"
base_branch = "main"
discover = "org"
"""
)


def org_data(*rows, installed=True):
    """An invented organisation, example-org, with the app installed in it or not."""
    return {
        "installed_orgs": ["example-org"] if installed else [],
        "repos": [{"full_name": "example-org/app"}, *rows],
    }


def names(project):
    return [e.repo for e in discovery.project_repos(project)]


def test_rockit_lists_every_repository_of_its_organisation_but_the_archived(use_gateway):
    spy = use_gateway(Spy(shipped_gateway()))
    rockit = get_registry().project("rockit")
    assert rockit.discover == "org" and rockit.root == "Nascence-Biomed/rockit"
    assert discovery.refresh(rockit) == ("Nascence-Biomed/rockit-interfaces",)
    assert spy.calls == [("list_owner_repos", "Nascence-Biomed")]
    entries = discovery.project_repos(rockit)
    assert [(e.repo, e.role) for e in entries] == [
        ("Nascence-Biomed/rockit", "root"),
        ("Nascence-Biomed/rockit-interfaces", "other"),
    ]
    assert "Nascence-Biomed/example-archived" not in names(rockit)
    rows = ProjectRepo.objects.filter(project="rockit")
    assert {(r.repository.full_name, r.source) for r in rows} == {
        ("Nascence-Biomed/rockit", "config"),
        ("Nascence-Biomed/rockit-interfaces", "org"),
    }


def test_a_page_reads_what_housekeeping_saved_and_never_asks_github(use_gateway):
    spy = use_gateway(Spy(shipped_gateway()))
    rockit = get_registry().project("rockit")
    assert discovery.discovered_repos(rockit) == ()  # before the first run: none, and not asked
    first = discovery.refresh(rockit)
    spy.reset()
    assert discovery.discovered_repos(rockit) == first
    assert names(rockit)[1:] == list(first)
    assert spy.calls == []


def test_a_new_repository_in_the_organisation_is_included_at_the_next_refresh(
    use_gateway, use_registry
):
    whole = use_registry(ORG_PROJECT).project("whole")
    use_gateway(gateway_from(org_data({"full_name": "example-org/driver"})))
    assert discovery.refresh(whole) == ("example-org/driver",)
    # a repository made since, and one archived since: the next run follows both
    use_gateway(
        gateway_from(
            org_data(
                {"full_name": "example-org/driver", "archived": True},
                {"full_name": "example-org/new-tool"},
            )
        )
    )
    assert discovery.refresh(whole) == ("example-org/new-tool",)
    assert names(whole) == ["example-org/app", "example-org/new-tool"]


def test_private_repositories_are_listed_only_where_the_app_is_installed(use_gateway, use_registry):
    whole = use_registry(ORG_PROJECT).project("whole")
    rows = (
        {"full_name": "example-org/open-lib"},
        {"full_name": "example-org/secret-lib", "private": True},
    )
    use_gateway(gateway_from(org_data(*rows, installed=False)))
    assert discovery.refresh(whole) == ("example-org/open-lib",)
    use_gateway(gateway_from(org_data(*rows, installed=True)))
    assert discovery.refresh(whole) == ("example-org/open-lib", "example-org/secret-lib")


def test_an_owner_it_can_read_nothing_of_lists_nothing(use_gateway, use_registry):
    whole = use_registry(ORG_PROJECT).project("whole")
    use_gateway(gateway_from({"repos": [{"full_name": "someone-else/thing"}]}))
    assert discovery.refresh(whole) == ()
    assert names(whole) == ["example-org/app"]  # the config's root still


def test_an_outage_keeps_the_saved_list(use_gateway):
    use_gateway(shipped_gateway())
    rockit = get_registry().project("rockit")
    first = discovery.refresh(rockit)
    simulate_outage(True)
    with pytest.raises(GitHubUnavailable):
        discovery.refresh(rockit)
    assert discovery.discovered_repos(rockit) == first


def test_the_root_and_extra_repositories_are_listed_once(use_gateway, use_registry):
    registry = use_registry(
        ORG_PROJECT.replace(
            'discover = "org"', 'discover = "org"\nextra_repos = ["EXAMPLE-ORG/tools", "x/y"]'
        )
    )
    use_gateway(gateway_from(org_data({"full_name": "example-org/tools"}, {"full_name": "x/y"})))
    whole = registry.project("whole")
    discovery.refresh(whole)
    listed = [n.lower() for n in names(whole)]
    assert listed == ["example-org/app", "example-org/tools", "x/y"]
    assert ProjectRepo.objects.filter(project="whole", source="org").count() == 0
