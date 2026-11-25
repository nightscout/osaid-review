"""What a run sends to its backend: the inputs, built in one place.

In this order: the strategy's `pr_inputs` for the repository's role in the project, then its
`fixed_inputs`, then the form's validated values. Every value is a string. The templates are
filled in from a fixed dictionary built from the saved pull request (never from a request), by
`registry.templates.render`, which inserts text once and never reads it again: a title or branch
holding `{pr.url}` goes in as those characters.

For a pull request in a fork, the role is the ancestor's, but `pr.repo` and `pr.number` are the
fork's own: that is what the backend must fetch.
"""

from collections.abc import Mapping

from pulls.models import PullRequest
from registry import templates
from registry.model import Strategy


def template_values(pr: PullRequest, project_key: str, run_id: int) -> dict[str, str]:
    return {
        "pr.url": pr.github_url,
        "pr.repo": pr.repo,
        "pr.number": str(pr.number),
        "pr.head_sha": pr.head_sha,
        "pr.head_ref": pr.head_ref,
        "project.key": project_key,
        "run.id": str(run_id),
    }


def build_inputs(
    strategy: Strategy,
    role: str,
    pr: PullRequest,
    run_id: int,
    form_inputs: Mapping[str, str],
) -> dict[str, str]:
    """The inputs of a run for `pr`, whose repository has `role` in the strategy's project."""
    values = template_values(pr, strategy.project_key, run_id)
    inputs: dict[str, str] = {}
    for layer in (strategy.pr_inputs.get(role, {}), strategy.fixed_inputs):
        for name, template in layer.items():
            inputs[name] = templates.render(template, values)
    for name, value in form_inputs.items():
        # the config already refuses a field that shares a name with a template input; this keeps
        # it true whatever the config says
        inputs.setdefault(name, str(value))
    return inputs
