"""A project's submodules follow a branch (`branch =` in .gitmodules): its lists show the pull
requests into that branch unless asked for all; and Your projects are those a person is part of
(write access, a team) or has been asked to review a pull request of."""

from django.test import RequestFactory

from accounts.access import Decision
from api import queries
from github.gateway import PullInfo
from pulls import discovery, listing
from pulls.membership import Listings
from pulls.models import ProjectRepo
from registry import get_registry
from tests.pulls_helpers import body, discover, gateway_from, shipped_data

# ---------------------------------------------------------------- reading the branches

FILE = """
[submodule "a"]
	path = a
	url = https://github.com/o/followed
	branch = trio-next-dev
[submodule "b"]
	path = b
	url = https://github.com/o/two.git
	branch = main
[submodule "c"]
	path = c
	url = https://github.com/o/two
	branch = dev
[submodule "d"]
	path = d
	url = https://github.com/o/mixed
	branch = dev
[submodule "e"]
	path = e
	url = https://github.com/o/MIXED
[submodule "f"]
	path = f
	url = https://github.com/o/plain
[submodule "g"]
	path = g
	url = https://gitlab.com/o/elsewhere
	branch = main
[submodule "h"]
	path = h
	url = https://github.com/o/dot
	branch = .
"""


def test_a_submodules_branch_is_read_with_its_repository():
    assert discovery.parse_submodules(FILE) == [
        ("o/followed", ("trio-next-dev",)),
        ("o/two", ("main", "dev")),  # two submodules of one repository: either branch
        ("o/mixed", ()),  # one of them follows the default branch: any
        ("o/plain", ()),
        ("o/dot", (".",)),
    ]
    assert discovery.parse_gitmodules(FILE) == [
        "o/followed",
        "o/two",
        "o/mixed",
        "o/plain",
        "o/dot",
    ]


def test_a_branch_that_is_a_dot_is_the_roots_own_base_branch(db):
    class Root:
        def read_file(self, full_name, path, ref):
            return FILE

    found = dict(discovery._from_gitmodules(get_registry().project("trio"), Root()))
    assert found["o/dot"] == ("dev",)  # Trio's base branch


# ---------------------------------------------------------------- the lists

GITMODULES = """
[submodule "OmnipodKit"]
	path = OmnipodKit
	url = https://github.com/loopandlearn/OmnipodKit
	branch = trio-next-dev
[submodule "LoopKit"]
	path = LoopKit
	url = https://github.com/loopandlearn/LoopKit.git
"""


def branch_data(**asked) -> dict:
    """The shipped data with Trio's OmnipodKit following trio-next-dev and its LoopKit following
    no branch, and a pull request into each kind of branch. `asked` is who is asked to review
    each (by its number)."""
    data = shipped_data()
    for repo in data["repos"]:
        if repo["full_name"] == "nightscout/Trio":
            repo["gitmodules"]["dev"] = GITMODULES
    data["pulls"] += [
        {
            "repo": "loopandlearn/OmnipodKit",
            "number": 9801,
            "title": "Into the next-dev branch",
            "author": "x",
            "base_ref": "next-dev",
            "requested_reviewers": asked.get("9801", []),
        },
        {
            "repo": "loopandlearn/OmnipodKit",
            "number": 9802,
            "title": "Into the branch Trio follows",
            "author": "y",
            "base_ref": "trio-next-dev",
            "requested_reviewers": asked.get("9802", []),
        },
        {
            "repo": "loopandlearn/LoopKit",
            "number": 9803,
            "title": "Into the default branch",
            "author": "z",
            "base_ref": "dev",
        },
    ]
    return data


def test_discovery_saves_the_branches_each_submodule_follows(db, use_gateway):
    use_gateway(gateway_from(branch_data()))
    discover()
    rows = {r.repository.full_name: r.branches for r in ProjectRepo.objects.filter(project="trio")}
    assert rows["loopandlearn/OmnipodKit"] == ["trio-next-dev"]
    assert rows["loopandlearn/LoopKit"] == []
    assert rows["nightscout/Trio"] == [] and rows["jwoglom/TandemKit"] == []
    assert discovery.branches_map()["trio"] == {"loopandlearn/omnipodkit": ("trio-next-dev",)}
    entries = {e.repo: e.branches for e in discovery.project_repos(get_registry().project("trio"))}
    assert entries["loopandlearn/OmnipodKit"] == ("trio-next-dev",)
    assert entries["nightscout/Trio"] == ()


def test_a_list_leaves_out_pull_requests_into_other_branches_unless_all_are_asked_for(
    local_client, use_gateway
):
    use_gateway(gateway_from(branch_data()))
    discover()
    page = body(local_client.get("/p/trio/"))
    assert "Into the branch Trio follows" in page
    assert "Into the default branch" in page  # LoopKit follows no branch: every one counts
    assert "Into the next-dev branch" not in page
    assert '<input type="checkbox" name="branches" value="all">Show all branches' in page
    everything = body(local_client.get("/p/trio/?branches=all"))
    assert "Into the next-dev branch" in everything
    assert 'name="branches" value="all" checked>Show all branches' in everything


def test_a_pull_request_into_a_branch_another_project_does_not_follow_shows_there_only(
    local_client, use_gateway
):
    # Loop lists OmnipodKit without a branch: the pull request into next-dev is its
    use_gateway(gateway_from(branch_data()))
    discover()
    local_client.get("/p/trio/")
    loop = body(local_client.get("/p/loop/"))
    assert "Into the next-dev branch" in loop and "Into the branch Trio follows" in loop


def test_the_api_follows_the_same_branches_for_a_project_and_for_all_branches(
    local_client, use_gateway
):
    use_gateway(gateway_from(branch_data()))
    discover()
    local_client.get("/p/trio/")  # reads and saves the pull requests
    request = RequestFactory().get("/")

    def numbers(**params):
        found = queries.pulls({"project": "trio", **params}, request)
        return {n for n in found.values_list("number", flat=True) if n >= 9800}

    assert numbers() == {9802, 9803}
    assert numbers(all_branches="true") == {9801, 9802, 9803}


# ---------------------------------------------------------------- Your projects


class Person:
    is_authenticated = True

    def __init__(self, login):
        self.login = login

    def get_username(self):
        return self.login


def keys(decisions, login, listings=None):
    registry = get_registry()
    return [p.key for p in listing.your_projects(registry, decisions, login, listings)]


def test_a_project_is_yours_when_you_are_part_of_it_with_no_test_needed(db, use_gateway):
    use_gateway(gateway_from(shipped_data()))
    discover()
    part = {"nocturne": Decision(False, "", involved=True)}
    assert keys(part, "someone") == ["nocturne"]  # Nocturne has no strategy
    assert keys({"trio": Decision(True, "", involved=False)}, "someone") == []
    assert keys({}, "") == []


def test_a_project_is_yours_when_github_asked_you_to_review_a_pull_request_of_it(
    db, local_client, use_gateway
):
    use_gateway(gateway_from(branch_data(**{"9802": ["asked-one", "ASKED-two"]})))
    discover()
    local_client.get("/p/trio/")  # reads and saves the pull requests
    listings = Listings.load()
    assert "trio" in keys({}, "asked-one", listings)
    assert "trio" in keys({}, "asked-two", listings)  # logins are not case sensitive
    assert "trio" not in keys({}, "someone-else", listings)


def test_being_asked_to_review_a_pull_request_into_a_branch_it_does_not_follow_is_not_enough(
    db, local_client, use_gateway
):
    use_gateway(gateway_from(branch_data(**{"9801": ["asked-one"]})))
    discover()
    local_client.get("/p/trio/?branches=all")
    # Trio follows trio-next-dev there; Loop lists the repository whole, so it is Loop's
    assert keys({}, "asked-one", Listings.load()) == ["loop"]


def test_the_requested_reviewers_are_saved_with_the_pull_request(db, local_client, use_gateway):
    use_gateway(gateway_from(branch_data(**{"9802": ["asked-one"]})))
    discover()
    local_client.get("/p/trio/")
    from pulls.models import PullRequest

    saved = PullRequest.objects.get(repository__full_name="loopandlearn/OmnipodKit", number=9802)
    assert saved.requested_reviewers == ["asked-one"]
    assert PullInfo.__dataclass_fields__["requested_reviewers"].default == ()
