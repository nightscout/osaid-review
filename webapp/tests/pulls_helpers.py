"""Shared pieces of the pull request tests (not collected as tests)."""

import re
import tomllib
from pathlib import Path

from accounts.local_users import load_local_users
from github import GitHubUnavailable
from github.fixtures import FixtureGateway, Identity
from github.gateway import RowFacts, RowFactsPage
from registry.testing import CONNECTIONS
from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES

SHIPPED_CONFIG = Path(__file__).resolve().parent.parent / "config" / "projects.toml"
SWITCH = "/accounts/local/switch/"


def _without_loops_strategy(text: str) -> str:
    """The shipped projects as these tests were written against: Loop with no strategy (and so
    with forks left on), the one project of the repository its tests add strategies to."""
    start = text.index("forks = false                       # as Trio's")
    end = text.rindex("\n# -", 0, text.index("[projects.nocturne]")) + 1  # Nocturne's heading
    return text[:start] + text[end:]


# The shipped projects, without Loop's strategy: the world most page tests are written in
NO_LOOP_TEST = _without_loops_strategy(SHIPPED_CONFIG.read_text())

# Those projects with fork support on for all of them
FORKS_ON = NO_LOOP_TEST.replace("forks = false", "forks = true")


def _no_forks(text: str) -> str:
    """The shipped projects with every one's forks off (Nocturne's, Rockit's, UnifiedAID's and
    Simulators' are on unless they say)."""
    for anchor, count in (('discover = "none"', 2), ('discover = "org"', 2)):
        assert text.count(anchor) == count
        text = text.replace(anchor, f"forks = false\n{anchor}")
    return text


# The shipped projects, none of which takes forks
NO_FORKS = _no_forks(SHIPPED_CONFIG.read_text())

# A strategy for the second project, so one repository (listed by both) offers two, each with its
# own access rule
SECOND_STRATEGY = """
[projects.loop.strategies.check]
label = "Build check"
summary = "Builds the pull request and starts it."
runs_on = "Some machines"
typical_minutes = [5, 10]
max_per_user = 4
driver = "fake"
result = "osaid_review_result"
"""
WITH_SECOND_STRATEGY = FORKS_ON + SECOND_STRATEGY

# And one for the third, whose people need write access to its repository
THIRD_STRATEGY = """
[projects.nocturne.strategies.check]
label = "Smoke test"
summary = "Opens the app and looks around."
runs_on = "A cloud runner"
typical_minutes = [3, 6]
max_per_user = 5
driver = "fake"
result = "osaid_review_result"
"""
WITH_ALL_STRATEGIES = WITH_SECOND_STRATEGY + THIRD_STRATEGY


def with_private_kit(text: str) -> str:
    """`text` (the shipped projects without Loop's strategy, as above) with an invented private
    repository, example-org/private-kit (in the fixtures), among Trio's and Loop's extra
    repositories, and named in `can_read_private` by Trio's two runners that start things: the
    one place the tests meet a private repository. Loop's strategy, if the text adds one, does
    not read it. A private repository is not in the shipped file, so a test that wants one asks."""
    extra = 'extra_repos = ["jwoglom/TandemKit"]'
    runner = "max_per_user = 6\n"
    assert text.count(extra) == 2
    text = text.replace(extra, 'extra_repos = ["jwoglom/TandemKit", "example-org/private-kit"]')
    # Trio's runners only: Rockit's say which private repositories they read themselves
    end = text.index("[projects.loop]")
    trio, rest = text[:end], text[end:]
    assert trio.count(runner) == 2
    return trio.replace(runner, runner + 'can_read_private = ["example-org/private-kit"]\n') + rest


PRIVATE_FORKS_ON = with_private_kit(FORKS_ON)
PRIVATE_WITH_SECOND_STRATEGY = with_private_kit(WITH_SECOND_STRATEGY)
PRIVATE_WITH_ALL_STRATEGIES = with_private_kit(WITH_ALL_STRATEGIES)


def shipped_data() -> dict:
    with SHIPPED_FIXTURES.open("rb") as handle:
        return tomllib.load(handle)


STRANGER_FORK = "no-access-example/Trio"  # its owner passes no project's rule


def with_stranger_fork(data: dict) -> dict:
    """The data with a public fork of nightscout/Trio owned by no-access-example (who passes no
    project's rule, so may not use osaid-review), and an open pull request in it, #5."""
    fork = {"full_name": STRANGER_FORK, "id": 1000090, "default_branch": "main"}
    data["repos"].append({**fork, "parent": "nightscout/Trio"})
    data["pulls"].append(
        {
            "repo": STRANGER_FORK,
            "number": 5,
            "title": "A bigger bolus button",
            "body": "An experiment in a fork.",
            "author": "no-access-example",
            "association": "OWNER",
            "head_ref": "bigger-button",
            "base_ref": "main",
            "updated_hours_ago": 3,
        }
    )
    return data


def local_identities() -> dict[str, Identity]:
    return {
        user.login: Identity(teams=set(user.teams), permissions=dict(user.permissions))
        for user in load_local_users()
    }


class FactsGateway(FixtureGateway):
    """The invented GitHub data with `row_facts` added, so the lists have checks, review states,
    sizes and comment counts to show. Every open pull request gets passing checks, an approval,
    two comments and +10 -4 at its own head commit, unless `facts` says otherwise (key:
    (repository, number)). `facts_down` makes reading them fail while the lists still work."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.facts: dict[tuple[str, int], RowFacts] = {}
        self.facts_down = False

    def row_facts(self, full_name: str, count: int | None = None) -> RowFactsPage:
        if self.facts_down:
            raise GitHubUnavailable("facts are down")
        repo = self._visible(full_name).info.full_name
        found = {}
        newest = sorted(
            (p for p in self.pulls if p.repo == repo and p.state == "open"),
            key=lambda p: p.updated_at,
            reverse=True,
        )
        for pull in newest if count is None else newest[: max(count, 0)]:
            found[pull.number] = self.facts.get(
                (repo, pull.number),
                RowFacts(pull.number, pull.head_sha, "success", 0, 0, 3, "approved", 2, 10, 4),
            )
        return RowFactsPage(found)


def gateway_from(data: dict) -> FactsGateway:
    return FactsGateway.from_data(data, local_identities())


def shipped_gateway() -> FactsGateway:
    return gateway_from(shipped_data())


def hand_gateway() -> FactsGateway:
    """The shipped data with its hand-written histories (jwoglom/TandemKit#9004's conversation,
    nightscout/nocturne#9020's held workflows) instead of invented ones for every pull request."""
    return FactsGateway.from_path(
        SHIPPED_FIXTURES, local_identities(), pulls_path=SHIPPED_PULL_FIXTURES
    )


class Spy:
    """Wraps a gateway and records every call as (method, *args)."""

    def __init__(self, inner):
        self.inner = inner
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        attribute = getattr(self.inner, name)
        if not callable(attribute):
            return attribute

        def recorded(*args, **kwargs):
            self.calls.append((name, *args))
            return attribute(*args, **kwargs)

        return recorded

    def count(self, name: str) -> int:
        return sum(1 for call in self.calls if call[0] == name)

    def reset(self) -> None:
        self.calls.clear()


def post(client, path, **data):
    client.get("/strategies/")  # makes sure the CSRF cookie exists
    data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
    return client.post(path, data)


def switch(client, login):
    return post(client, SWITCH, login=login, next="/")


def body(response) -> str:
    return response.content.decode()


_TEST = re.compile(r'<li class="run-card( off)?" id="[^"]*" data-test="([^"]*)">(.*?)</li>', re.S)


def listed_tests(html: str) -> list[tuple[str, bool, bool]]:
    """(test, Manual offered, Autofill offered) of each test on the Agentic testing tab, in
    order: "trio/simulator"."""
    return [
        (m.group(2), ">Manual</a>" in m.group(3), "Autofill</button>" in m.group(3))
        for m in _TEST.finditer(html)
    ]


def words_of(html: str, value: str) -> str:
    """The words of one test on the tab, as one line."""
    found = next(m for m in _TEST.finditer(html) if m.group(2) == value)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(3))).strip()


def form_card(html: str) -> str:
    """The strategy's form on a test's own page."""
    return html.split('class="strategy-form run-card"')[1].split("</form>")[0]


__all__ = ["CONNECTIONS"]


def github_says(monkeypatch, repo: str, number: int, **changes) -> None:
    """Make the local-mode fixture gateway describe one pull request differently (a push, a
    close) for the rest of the test. The pages read GitHub's answer and bring the saved copy up
    to date, so a change made only to the saved copy would be undone."""
    from dataclasses import replace

    from github import get_gateway

    gateway = get_gateway()
    pulls = [
        replace(p, **changes) if (p.repo, p.number) == (repo, number) else p for p in gateway.pulls
    ]
    monkeypatch.setattr(gateway, "pulls", pulls)


def discover() -> None:
    """What housekeeping's discovery step saves, read through the gateway in place now: in a
    deployment it has run before any page is served (housekeeping.run)."""
    from pulls import discovery
    from registry import get_registry

    for project in get_registry().projects:
        discovery.refresh(project)
