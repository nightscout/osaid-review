"""Shared pieces of the run tests (not collected as tests)."""

from datetime import timedelta

from django.utils import timezone

from registry.loader import load_text
from registry.testing import CONNECTIONS
from runs.forms import StrategyForm
from tests.pulls_helpers import FORKS_ON, body, post  # noqa: F401  (re-exported)

# A strategy with a field of every type, one that depends on another and one only some
# repositories offer, in a project with a root and one other repository.
FORM_CONFIG = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ permission = "write" }]
root = "o/demo"
base_branch = "main"
discover = "none"
extra_repos = ["o/other"]

[projects.demo.strategies.s]
label = "Check"
summary = "Looks at it."
runs_on = "Some machines"
typical_minutes = [1, 2]
max_active = 2
max_per_user_per_day = 3
driver = "fake"
result = "osaid_review_result"

[[projects.demo.strategies.s.fields]]
input = "notes"
label = "Notes"
type = "text"
max_length = 20
help = "Say what to look at."

[[projects.demo.strategies.s.fields]]
input = "mode"
label = "Mode"
type = "choice"
default = "a"
choices = [
  { value = "a", label = "Alpha" },
  { value = "b", label = "Beta" },
  { value = "c", label = "Gamma", only_repos = ["o/other"] },
]

[[projects.demo.strategies.s.fields]]
input = "detail"
label = "Detail"
type = "choice"
default = "x"
show_if = { mode = "b" }
choices = [{ value = "x", label = "Extra" }, { value = "y", label = "Why" }]

[[projects.demo.strategies.s.fields]]
input = "needed"
label = "Needed"
type = "text"
max_length = 10
required = true
show_if = { mode = "b" }

[[projects.demo.strategies.s.fields]]
input = "verbose"
label = "Verbose"
type = "bool"

[[projects.demo.strategies.s.fields]]
input = "loud"
label = "Loud"
type = "bool"
default = true

[[projects.demo.strategies.s.fields]]
input = "count"
label = "Count"
type = "number"
min = 1
max = 5
default = 2

[[projects.demo.strategies.s.fields]]
input = "branch"
label = "Branch"
type = "branch"
"""
)


def demo_strategy(text: str = FORM_CONFIG):
    return load_text(text, "test projects.toml").project("demo").strategy("s")


def make_form(data=None, *, repo: str = "o/demo", role: str = "root", **kwargs) -> StrategyForm:
    return StrategyForm(demo_strategy(), repo, role, data=data, **kwargs)


def age(run, **delta) -> None:
    """Make a saved run older by `delta` (hours=2, ...)."""
    from runs.models import TestRun

    TestRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(**delta))


# A small project on the shipped repositories, its one strategy run by the second driver, for the
# tests that start runs without local mode (the stand-in is then the strategy's own choice)
DEPLOYED = (
    CONNECTIONS
    + """
[projects.demo]
name = "Demo"
access = [{ team = "nightscout/trio-codeowners" }]
root = "nightscout/Trio"
base_branch = "dev"
discover = "none"
extra_repos = ["jwoglom/TandemKit"]

[projects.demo.strategies.s]
label = "Check"
summary = "Looks at it."
runs_on = "Some machines"
typical_minutes = [1, 2]
max_active = 2
max_per_user_per_day = 3
driver = "fake"
result = "osaid_review_result"
can_read_private = ["jwoglom/TandemKit"]

[projects.demo.strategies.s.pr_inputs]
root = { url = "{pr.url}" }
other = { extra = "{pr.repo}#{pr.number}" }

[[projects.demo.strategies.s.fields]]
input = "note"
label = "Note"
type = "text"
max_length = 50

[[projects.demo.strategies.s.fields]]
input = "mode"
label = "Mode"
type = "choice"
default = "a"
choices = [{ value = "a", label = "Alpha" }, { value = "b", label = "Beta" }]
"""
)
