"""Dispatches a `workflow_dispatch` GitHub Actions workflow, follows its run, cancels it and
exposes its artifacts. Covers any strategy whose runner is a workflow, whoever hosts it
(start, sync, cancel and artifacts arrive in milestones 5, 6 and 7)."""

from registry import templates
from registry.model import REPO_PATTERN

from .base import ArtifactSource, Run, Started, Status, Strategy, register_driver


class GithubWorkflowDriver:
    key = "github_workflow"
    capabilities = frozenset({"steps", "cancel"})
    # key -> required
    config_keys = {
        "repo": True,  # owner/name of the repository that holds the workflow
        "workflow": True,  # the workflow's file name
        "ref": True,  # the branch or tag of that repository to run it from
        "job": True,  # the job whose steps are shown as progress
        "match_run_name": False,  # fallback: how to recognise the run by its name
    }
    needs_connection = True

    def validate(self, strategy: Strategy) -> None:
        options = strategy.options
        for name in ("repo", "workflow", "ref", "job"):
            value = options.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'"{name}" must be a non-empty string')
        if not REPO_PATTERN.fullmatch(options["repo"]):
            raise ValueError(f'"repo" must look like owner/name, not "{options["repo"]}"')
        if "match_run_name" in options:
            template = options["match_run_name"]
            if not isinstance(template, str):
                raise ValueError('"match_run_name" must be a string')
            problems = templates.check(template, strategy.input_names())
            if problems:
                raise ValueError(f"match_run_name: {'; '.join(problems)}")

    def start(self, run: Run, inputs: dict[str, str]) -> Started:
        raise NotImplementedError("Arrives in milestone 5.")

    def sync(self, run: Run) -> Status:
        raise NotImplementedError("Arrives in milestone 6.")

    def cancel(self, run: Run) -> None:
        raise NotImplementedError("Arrives in milestone 6.")

    def artifacts(self, run: Run) -> ArtifactSource:
        raise NotImplementedError("Arrives in milestone 7.")


register_driver(GithubWorkflowDriver())
