from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.demo import seed_runs
from runs.models import TestRun

FOLDER = Path(settings.BASE_DIR) / "fixtures" / "pressure"
PREFIX = "pressure-"


class Command(BaseCommand):
    help = (
        "Local demo only: add invented runs that make the test form's limits bite. 'busy' fills "
        "the Simulator test's two slots (open a pull request as anyone who can start it); "
        "'used-up' uses up example-dev's six tests a day; 'clear' removes what this command "
        "added. Idempotent."
    )

    def add_arguments(self, parser):
        parser.add_argument("what", choices=("busy", "used-up", "clear"))

    def handle(self, *args, **options):
        if not getattr(settings, "LOCAL_MODE", None):
            raise CommandError("This adds invented demo runs, so it works in local mode only.")
        what = options["what"]
        if what == "clear":
            found = [r for r in TestRun.objects.all() if _seeded(r).startswith(PREFIX)]
            for run in found:
                run.delete()
            self.stdout.write(f"Removed {len(found)} demo runs.")
            return
        created, _ = seed_runs(FOLDER / f"{what}.toml")
        self.stdout.write(f"{created} demo runs added.")


def _seeded(run: TestRun) -> str:
    return str(run.driver_state.get("seeded", ""))
