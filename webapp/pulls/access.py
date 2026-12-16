"""What a person sees where a project's strategies meet their access: Test, View only or
nothing. The access decisions come from accounts.access, made on the project's own repository,
never on the repository a pull request is in."""

from dataclasses import dataclass

from accounts.access import Decision
from registry.model import Project, Strategy, same_repo

from .membership import Member, is_through_ancestor

OWNING_A_FORK = "Owning this fork does not count."


@dataclass(frozen=True)
class Action:
    kind: str  # "test" | "view_only" | "none"
    project: str  # the project's name
    reason: str = ""  # why View only, in a sentence


def applicable(project: Project, member: Member) -> list[Strategy]:
    """The project's strategies that apply to a repository in this role, of those the person may
    see (accounts.repo_access). A fork counts as the repository it was forked from. None in a
    fork that is only shown because its owner may use osaid-review (Member.forks_off): the
    project takes no forks."""
    if member.forks_off:
        return []
    from accounts import repo_access

    shown = repo_access.current().strategies(project)
    return [s for s in shown if s.applies_to(member.counts_as, member.role)]


def forks_off_reason(*projects: Project) -> str:
    """Why nothing is offered on a fork that is only shown (Member.forks_off), in the projects
    it is shown under."""
    names = [project.name for project in projects]
    named = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return f"Pull requests in forks of {named} are not offered for testing here."


def owns(login: str, repo: str) -> bool:
    return same_repo(repo.split("/", 1)[0], login)


def view_only_reason(decision: Decision | None, member: Member, repo: str, login: str) -> str:
    """The sentence behind "View only"; for a fork its owner is told that owning it does not
    help."""
    text = decision.reason if decision else "You cannot start tests in this project."
    if is_through_ancestor(member, repo) and owns(login, repo):
        text = f"{text} {OWNING_A_FORK}"
    return text


def action_for(
    project: Project, member: Member, repo: str, decisions: dict[str, Decision], login: str
) -> Action:
    if not applicable(project, member):
        return Action("none", project.name)
    decision = decisions.get(project.key)
    if decision is not None and decision.allowed:
        return Action("test", project.name)
    return Action("view_only", project.name, view_only_reason(decision, member, repo, login))
