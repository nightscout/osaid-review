"""What a run sends: the pull request's inputs by role, the fixed ones, then the form's."""

import pytest
from django.utils import timezone

from pulls.models import PullRequest
from pulls.repositories import for_name
from registry.loader import load_path, load_text
from registry.testing import CONNECTIONS
from runs.inputs import build_inputs, template_values
from tests.pulls_helpers import SHIPPED_CONFIG

pytestmark = pytest.mark.django_db


def make_pr(repo="nightscout/Trio", number=9001, **values):
    fields = {
        "title": "A title",
        "author_login": "someone",
        "head_ref": "a-branch",
        "head_sha": "a" * 40,
        "base_ref": "dev",
        "updated_at": timezone.now(),
        "seen_at": timezone.now(),
        "html_url": f"https://github.com/{repo}/pull/{number}",
    }
    fields.update(values)
    return PullRequest.objects.update_or_create(
        repository=for_name(repo), number=number, defaults=fields
    )[0]


@pytest.fixture(scope="module")
def shipped_strategy():
    return load_path(SHIPPED_CONFIG).project("trio").strategy("simulator")


def test_the_root_repository_gets_its_pull_request_url(shipped_strategy):
    pr = make_pr("nightscout/Trio", 9001)
    inputs = build_inputs(shipped_strategy, "root", pr, 5, {"pump": "faketandem"})
    assert inputs == {
        "trio": "https://github.com/nightscout/Trio/pull/9001",
        "app": "trio",  # a fixed input: the harness's job run takes the app by name
        "pump": "faketandem",
    }


def test_another_repository_gets_the_submodule_input_instead(shipped_strategy):
    pr = make_pr("jwoglom/TandemKit", 9004)
    inputs = build_inputs(shipped_strategy, "other", pr, 5, {"trio": "dev"})
    assert inputs == {"submodules": "jwoglom/TandemKit#9004", "app": "trio", "trio": "dev"}
    assert all(isinstance(v, str) for v in inputs.values())


def test_a_pull_request_in_a_fork_sends_the_forks_own_repository_and_number(shipped_strategy):
    # a fork of the root counts as the root (its role) but is fetched from where it is
    pr = make_pr("example-dev/Trio", 12)
    assert build_inputs(shipped_strategy, "root", pr, 1, {}) == {
        "trio": "https://github.com/example-dev/Trio/pull/12",
        "app": "trio",
    }
    pr = make_pr("sample-contributor/TandemKit", 7)
    assert build_inputs(shipped_strategy, "other", pr, 1, {}) == {
        "submodules": "sample-contributor/TandemKit#7",
        "app": "trio",
    }


def test_there_is_no_input_for_a_role_the_strategy_does_not_name():
    registry = load_text(
        CONNECTIONS
        + """
[projects.p]
name = "P"
access = [{ permission = "write" }]
root = "o/p"
base_branch = "main"
discover = "none"
[projects.p.strategies.s]
label = "S"
summary = "s."
runs_on = "r"
typical_minutes = [1, 2]
max_active = 1
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
pr_inputs = { root = { url = "{pr.url}" } }
fixed_inputs = { app = "{project.key}-{run.id}" }
"""
    )
    strategy = registry.project("p").strategy("s")
    pr = make_pr("o/p", 3)
    assert build_inputs(strategy, "other", pr, 9, {}) == {"app": "p-9"}
    assert build_inputs(strategy, "root", pr, 9, {"x": "1"}) == {
        "url": "https://github.com/o/p/pull/3",
        "app": "p-9",
        "x": "1",
    }


def test_text_from_the_pull_request_goes_in_literally_and_is_never_read_again():
    registry = load_text(
        CONNECTIONS
        + """
[projects.p]
name = "P"
access = [{ permission = "write" }]
root = "o/p"
base_branch = "main"
discover = "none"
[projects.p.strategies.s]
label = "S"
summary = "s."
runs_on = "r"
typical_minutes = [1, 2]
max_active = 1
max_per_user_per_day = 1
driver = "fake"
result = "osaid_review_result"
fixed_inputs = { ref = "{pr.head_ref}", both = "{pr.head_ref}/{pr.number}" }
"""
    )
    strategy = registry.project("p").strategy("s")
    for branch in ("{pr.url}", "{run.id}", "{", "}{", "{pr.number}{pr.number}", "{unknown}"):
        pr = make_pr("o/p", 3, head_ref=branch)
        inputs = build_inputs(strategy, "root", pr, 9, {})
        assert inputs == {"ref": branch, "both": f"{branch}/3"}
    # and a title is never a template value at all
    assert "pr.title" not in template_values(make_pr("o/p", 4, title="{pr.url}"), "p", 1)


def test_a_form_field_cannot_override_an_input_the_config_sets(shipped_strategy):
    pr = make_pr("nightscout/Trio", 9001)
    inputs = build_inputs(shipped_strategy, "root", pr, 1, {"trio": "https://example.org/evil"})
    assert inputs["trio"] == "https://github.com/nightscout/Trio/pull/9001"
