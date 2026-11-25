from django.core.management.base import BaseCommand, CommandError

from github import get_gateway
from pulls import discovery, sync
from pulls.models import PullRequest
from registry import get_registry


def sync_projects(keys: list[str] | None = None) -> list[str]:
    """Read the open pull requests of every repository of the projects (all of them when `keys`
    is empty) now, whatever the age of the saved copy. Returns the repositories read."""
    registry = get_registry()
    unknown = [k for k in keys or [] if k not in registry.project_keys]
    if unknown:
        raise CommandError(f"No such project: {', '.join(unknown)}")
    gateway = get_gateway()
    projects = [registry.project(k) for k in keys] if keys else list(registry.projects)
    repos: dict[str, str] = {}
    for project in projects:
        for entry in discovery.project_repos(project, discovery.discovered_repos(project, gateway)):
            repos.setdefault(entry.repo.lower(), entry.repo)
    sync.refresh(repos.values(), force=True, gateway=gateway)
    return list(repos.values())


class Command(BaseCommand):
    help = "Read the open pull requests of a project's repositories now (all projects by default)."

    def add_arguments(self, parser):
        parser.add_argument("project", nargs="*", help="project key; default every project")

    def handle(self, *args, **options):
        repos = sync_projects(options["project"])
        open_count = PullRequest.objects.filter(state="open").count()
        self.stdout.write(f"Read {len(repos)} repositories; {open_count} open pull requests saved.")
