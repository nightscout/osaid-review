from django.core.management.base import BaseCommand

from pulls.management.commands.sync_prs import sync_projects
from pulls.models import PullRequest


class Command(BaseCommand):
    help = "Load the invented demo data (idempotent): every project's pull requests."

    def handle(self, *args, **options):
        repos = sync_projects()
        open_count = PullRequest.objects.filter(state="open").count()
        self.stdout.write(f"Synced {len(repos)} repositories; {open_count} open pull requests.")
