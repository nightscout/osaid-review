from django.core.management.base import BaseCommand, CommandError

from runs import execution
from runs.models import TestRun


class Command(BaseCommand):
    help = (
        "Move a run that the local stand-in driver executes on by one step "
        "(queued, then each step, then finished), so a local run can be followed by hand."
    )

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)

    def handle(self, *args, **options):
        try:
            run = TestRun.objects.get(pk=options["run_id"])
        except TestRun.DoesNotExist:
            raise CommandError(f"No run {options['run_id']}.") from None
        execution.advance(run)
        steps = ", ".join(
            f"{step['name']}: {step['conclusion'] or step['state']}"
            for step in run.steps
            if step["state"] != "queued"
        )
        self.stdout.write(f"Run {run.pk} is now {run.state_label.lower()}. {steps}".strip())
