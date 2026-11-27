from django.core.management.base import BaseCommand

from accounts.demo import seed_runs
from pulls.management.commands.sync_prs import sync_projects
from pulls.models import PullRequest


class Command(BaseCommand):
    help = (
        "Load the invented demo data (idempotent): every project's pull requests, and a run in "
        "every state and verdict (webapp/fixtures/seed_runs.toml), so every screen can be opened."
    )

    def handle(self, *args, **options):
        repos = sync_projects()
        open_count = PullRequest.objects.filter(state="open").count()
        self.stdout.write(f"Synced {len(repos)} repositories; {open_count} open pull requests.")
        created, there = seed_runs()
        self.stdout.write(f"Demo runs: {created} created, {there} already there.")
