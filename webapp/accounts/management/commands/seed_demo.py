from django.core.management.base import BaseCommand

from accounts.demo import seed_runs
from accounts.demo_extras import seed_extras
from housekeeping.run import run as housekeeping
from pulls.management.commands.sync_prs import sync_projects
from pulls.models import PullRequest
from runs.execution import stand_in_executes


class Command(BaseCommand):
    help = (
        "Load the invented demo data (idempotent): housekeeping first (each project's discovered "
        "repositories, as a deployment has them), every project's pull requests, and offline, a "
        "run in every state and verdict (webapp/fixtures/seed_runs.toml), so every screen can be "
        "opened. Where the GitHub data is real it only reads the pull requests."
    )

    def handle(self, *args, **options):
        record, _ = housekeeping()
        for step in record.steps:
            self.stdout.write(f"Housekeeping {step['step']}: {step['detail']}")
        repos = sync_projects()
        open_count = PullRequest.objects.filter(state="open").count()
        self.stdout.write(f"Synced {len(repos)} repositories; {open_count} open pull requests.")
        if not stand_in_executes():
            self.stdout.write("No demo runs: they belong to offline mode's invented pulls.")
            return
        created, there = seed_runs()
        self.stdout.write(f"Demo runs: {created} created, {there} already there.")
        extras = seed_extras()
        if extras:
            self.stdout.write(f"More demo data: {extras}.")
