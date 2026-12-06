from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from registry.loader import load_path
from registry.store import config_path


class Command(BaseCommand):
    help = (
        "Check webapp/config/projects.toml (or the file given) in full. "
        "Exits non-zero on any problem."
    )

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", help="a config file; default: the configured one")

    def handle(self, *args, **options):
        path = options["path"] or config_path()
        try:
            registry = load_path(path)
        except ImproperlyConfigured as error:
            raise CommandError(str(error)) from error
        for project in registry.projects:
            count = len(project.strategies)
            names = (
                ", ".join(
                    f"{s.key} with autofill" if s.autofill else s.key for s in project.strategies
                )
                or "none"
            )
            self.stdout.write(
                f"{project.key}: {project.name}, root {project.root}, "
                f"{count} strateg{'y' if count == 1 else 'ies'} ({names}), "
                f"{len(project.access)} access rule{'' if len(project.access) == 1 else 's'}"
            )
        self.stdout.write(
            f"OK: {len(registry.projects)} projects, {len(registry.connections)} connections"
        )
        from reviews import tools  # a warning, not a failure: CI checks the file, not a server

        lacking = tools.missing()
        if lacking:
            self.stderr.write(
                f"Warning: on this computer agentic review would report these as not run: "
                f"{', '.join(lacking)} (python deploy/tools/install.py installs them)."
            )
