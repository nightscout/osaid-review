"""Which projects a repository belongs to: listed, or through its nearest listed ancestor."""

from dataclasses import replace

import pytest

from github import GitHubUnavailable
from github.fixtures import simulate_outage
from pulls.membership import Listings, Member, could_belong, resolve
from pulls.models import Repository
from tests.pulls_helpers import (
    FORKS_ON,
    NO_FORKS,
    NO_LOOP_TEST,
    PRIVATE_FORKS_ON,
    Spy,
    discover,
    gateway_from,
    shipped_data,
    with_private_kit,
)


@pytest.fixture
def forks_on(use_registry):
    return use_registry(PRIVATE_FORKS_ON)


@pytest.fixture
def spy(db, use_gateway):
    data = shipped_data()
    data["repos"] += [
        # Forks of the library both Trio and Loop list, under different names
        {"full_name": "example-dev/LoopKit", "parent": "loopandlearn/LoopKit"},
        {"full_name": "example-dev/UpstreamKit", "parent": "LoopKit/LoopKit"},
        # A fork of a fork of Trio, and a chain too long to reach it
        {"full_name": "someone-else/Trio", "parent": "example-dev/Trio"},
        {"full_name": "chain/a", "parent": "chain/b"},
        {"full_name": "chain/b", "parent": "chain/c"},
        {"full_name": "chain/c", "parent": "nightscout/Trio"},
        {"full_name": "chain/e", "parent": "chain/a"},
        # A fork whose parent is private
        {"full_name": "example-dev/fork-of-hidden", "parent": "example-dev/private-kit"},
    ]
    spy = use_gateway(Spy(gateway_from(data)))
    discover()  # housekeeping, as before any page in a deployment
    spy.calls.clear()
    return spy


def members(resolution):
    return {(m.project, m.role, m.counts_as) for m in resolution.members}


def test_a_listed_repository_belongs_to_every_project_that_lists_it(spy, use_registry):
    use_registry(PRIVATE_FORKS_ON)
    root = resolve("nightscout/Trio")
    assert members(root) == {("trio", "root", "nightscout/Trio")}
    assert (root.readable, root.private, root.fork) == (True, False, False)
    shared = resolve("jwoglom/TandemKit")
    assert members(shared) == {
        ("trio", "other", "jwoglom/TandemKit"),
        ("loop", "other", "jwoglom/TandemKit"),
    }
    assert not shared.private
    hidden_kit = resolve("example-org/private-kit")
    assert members(hidden_kit) == {
        ("trio", "other", "example-org/private-kit"),
        ("loop", "other", "example-org/private-kit"),
    }
    assert hidden_kit.private and hidden_kit.readable  # the app is installed on it
    # a discovered submodule, spelled any way
    assert members(resolve("LOOPANDLEARN/omnipodkit")) == {
        ("trio", "other", "loopandlearn/OmnipodKit"),
        ("loop", "other", "loopandlearn/OmnipodKit"),
    }


def test_a_fork_belongs_through_its_parent_in_the_parents_role(spy, forks_on):
    fork = resolve("example-dev/Trio")
    assert members(fork) == {("trio", "root", "nightscout/Trio")}
    assert (fork.fork, fork.parent) == (True, "nightscout/Trio")
    # a fork of a repository that two projects list counts for both, as that repository
    other = resolve("sample-contributor/private-kit")
    assert members(other) == {
        ("trio", "other", "example-org/private-kit"),
        ("loop", "other", "example-org/private-kit"),
    }
    assert other.private and other.fork


def test_the_nearest_listed_ancestor_wins_not_the_root_of_the_fork_network(spy, forks_on):
    # loopandlearn/LoopKit is itself a fork of LoopKit/LoopKit. Trio lists the first, Loop the
    # second. A fork of the first belongs to Trio only, as the first's role.
    assert resolve("loopandlearn/LoopKit").fork
    assert members(resolve("example-dev/LoopKit")) == {("trio", "other", "loopandlearn/LoopKit")}
    assert members(resolve("example-dev/UpstreamKit")) == {("loop", "other", "LoopKit/LoopKit")}


def test_a_fork_of_a_fork_resolves_in_two_steps_and_no_more_than_three(spy, forks_on):
    assert members(resolve("someone-else/Trio")) == {("trio", "root", "nightscout/Trio")}
    assert members(resolve("chain/a")) == {("trio", "root", "nightscout/Trio")}  # three steps
    assert members(resolve("chain/e")) == set()  # four
    assert members(resolve("chain/c")) == {("trio", "root", "nightscout/Trio")}  # one


def test_forks_false_keeps_forks_out_but_not_the_repository_itself(spy, use_registry):
    from tests.pulls_helpers import NO_LOOP_TEST, SHIPPED_CONFIG

    use_registry(
        with_private_kit(NO_LOOP_TEST)
    )  # Trio has forks = false, Loop (no strategy) takes forks
    assert members(resolve("example-dev/Trio")) == set()
    assert members(resolve("nightscout/Trio")) == {("trio", "root", "nightscout/Trio")}
    # the nearest listed ancestor decides, even when it gives nothing: Loop (forks on) lists
    # LoopKit/LoopKit but the nearer loopandlearn/LoopKit is Trio's
    assert members(resolve("example-dev/LoopKit")) == set()
    # a fork of a repository both list belongs to the one that takes forks
    assert members(resolve("sample-contributor/private-kit")) == {
        ("loop", "other", "example-org/private-kit")
    }
    # shipped, both projects test with the harness and take no forks
    use_registry(SHIPPED_CONFIG)
    assert members(resolve("sample-contributor/private-kit")) == set()


def test_an_unreadable_repository_is_flagged_not_guessed(spy, forks_on):
    hidden = resolve("example-dev/private-kit")  # private, osaid-review not installed
    assert not hidden.readable
    assert hidden.members == ()
    assert not resolve("nobody/nothing").readable


def test_what_the_caller_knows_places_an_unreadable_fork(spy, forks_on):
    info = spy.inner.user_forks("example-dev", None)  # the readable ones...
    assert all(i.full_name != "example-dev/private-kit" for i in info)
    known = spy.inner._repos["example-dev/private-kit"].info
    placed = resolve("example-dev/private-kit", known=known)
    assert not placed.readable and placed.private
    assert members(placed) == {
        ("trio", "other", "example-org/private-kit"),
        ("loop", "other", "example-org/private-kit"),
    }


def test_a_public_repository_the_caller_knows_costs_no_call(spy, forks_on):
    known = spy.inner.get_repo("example-dev/Trio")
    spy.reset()
    assert members(resolve("example-dev/Trio", known=known)) == {
        ("trio", "root", "nightscout/Trio")
    }
    assert spy.count("get_repo") == 0


def test_the_walk_happens_once(spy, forks_on, clock):
    resolve("someone-else/Trio")
    assert spy.count("get_repo") == 2  # the repository, then its parent's parent is listed
    spy.reset()
    again = resolve("SOMEONE-ELSE/trio")
    assert spy.count("get_repo") == 0
    assert members(again) == {("trio", "root", "nightscout/Trio")}
    row = Repository.objects.get(full_name="someone-else/Trio")
    assert row.ancestor == "nightscout/Trio"
    assert row.memberships == [{"project": "trio", "role": "root"}]
    assert row.chain == ["example-dev/Trio", "nightscout/Trio"]
    clock.advance(86_401)
    resolve("someone-else/Trio")
    assert spy.count("get_repo") == 2


def test_an_unreadable_answer_is_checked_again_soon(spy, forks_on, clock):
    resolve("example-dev/private-kit")
    spy.reset()
    resolve("example-dev/private-kit")
    assert spy.count("get_repo") == 0
    clock.advance(61)  # someone may have installed the app since
    resolve("example-dev/private-kit")
    assert spy.count("get_repo") == 1


def test_the_saved_answer_follows_the_config_it_is_read_with(spy, use_registry):
    from tests.pulls_helpers import SHIPPED_CONFIG

    use_registry(FORKS_ON)
    assert members(resolve("example-dev/Trio"))
    use_registry(SHIPPED_CONFIG)
    assert not members(resolve("example-dev/Trio"))  # no new walk needed to see the change
    assert spy.count("get_repo") == 1


def test_an_outage_with_nothing_saved_raises_and_with_something_saved_does_not(
    spy, forks_on, clock
):
    resolve("example-dev/Trio")
    simulate_outage(True)
    with pytest.raises(GitHubUnavailable):
        resolve("sample-contributor/Trio")
    clock.advance(100_000)
    assert members(resolve("example-dev/Trio")) == {("trio", "root", "nightscout/Trio")}


def test_member_lookup_by_project(spy, forks_on):
    shared = resolve("jwoglom/TandemKit")
    assert shared.member("loop") == Member("loop", "other", "jwoglom/TandemKit")
    assert shared.member("nocturne") is None
    assert shared.project_keys == ("trio", "loop")


# ---------------------------------------------------------------- parents GitHub already named


def with_parents(spy, name):
    """The repository as the forks query describes it: with its parents."""
    info = spy.inner._repos[name.lower()].info
    return replace(info, parents=spy.inner._parents(info))


@pytest.mark.parametrize(
    "name", ["someone-else/Trio", "chain/a", "chain/e", "chain/c", "example-dev/LoopKit"]
)
def test_named_parents_give_the_walks_answer_with_no_call(spy, forks_on, name):
    walked = resolve(name)
    walked_row = Repository.objects.get(full_name=name)
    walked_chain, walked_ancestor = walked_row.chain, walked_row.ancestor
    Repository.objects.update(resolved_at=None)
    spy.reset()
    told = resolve(name, known=with_parents(spy, name))
    assert spy.count("get_repo") == 0
    assert members(told) == members(walked)
    row = Repository.objects.get(full_name=name)
    assert (row.chain, row.ancestor) == (walked_chain, walked_ancestor)


def test_a_private_fork_is_still_asked_about_but_its_named_parents_are_not(spy, forks_on):
    name = "sample-contributor/private-kit"
    resolved = resolve(name, known=with_parents(spy, name))
    assert [c[:2] for c in spy.calls if c[0] == "get_repo"] == [("get_repo", name)]
    assert resolved.readable and members(resolved)


def test_parents_that_do_not_start_at_the_parent_are_not_trusted(spy, forks_on):
    info = replace(spy.inner.get_repo("someone-else/Trio"), parents=("x/y",))
    spy.reset()
    assert members(resolve("someone-else/Trio", known=info)) == {
        ("trio", "root", "nightscout/Trio")
    }
    assert spy.count("get_repo") == 1  # walked as before


def test_could_belong_answers_from_what_github_said_alone(spy, use_registry):
    use_registry(PRIVATE_FORKS_ON)
    listings = Listings.load()
    spy.reset()
    assert could_belong(with_parents(spy, "chain/a"), listings)  # three steps up: Trio's root
    assert not could_belong(with_parents(spy, "chain/e"), listings)  # four
    assert could_belong(with_parents(spy, "example-dev/Trio"), listings)
    assert not could_belong(with_parents(spy, "example-dev/sample-chart-lib"), listings)
    assert could_belong(spy.inner.get_repo("chain/e"), listings)  # parents not named: maybe
    assert could_belong(spy.inner.get_repo("nightscout/Trio"), listings)  # listed itself
    # the nearest listed ancestor decides: Trio's, and Trio takes no forks here
    use_registry(with_private_kit(NO_LOOP_TEST))
    listings = Listings.load()
    assert not could_belong(with_parents(spy, "example-dev/LoopKit"), listings)
    assert could_belong(with_parents(spy, "example-dev/UpstreamKit"), listings)  # Loop's
    assert spy.count("get_repo") == 0


def test_with_no_project_taking_forks_only_a_listed_repository_could_belong(spy, use_registry):
    use_registry(NO_FORKS)
    listings = Listings.load()
    assert not listings.any_take_forks
    assert not could_belong(with_parents(spy, "example-dev/Trio"), listings)
    assert not could_belong(spy.inner.get_repo("example-dev/nocturne"), listings)
    assert could_belong(spy.inner.get_repo("loopandlearn/LoopKit"), listings)  # listed, a fork
