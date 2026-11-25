from django.core.management.base import BaseCommand, CommandError

from runs import results
from runs.models import COMPLETED, TestRun


class Command(BaseCommand):
    help = (
        "Collect a finished run's result again: read what the run left behind with the "
        "strategy's result adapter and replace the stored verdict, summary, comment and report."
    )

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)

    def handle(self, *args, **options):
        try:
            run = TestRun.objects.get(pk=options["run_id"])
        except TestRun.DoesNotExist:
            raise CommandError(f"No run {options['run_id']}.") from None
        if run.state != COMPLETED or run.conclusion != "success":
            raise CommandError(
                f"Run {run.pk} has no result to collect: it is {run.state_label.lower()}."
            )
        run.results_state = results.PENDING
        run.save(update_fields=["results_state"])
        results.collect(run)
        self.stdout.write(
            f"Run {run.pk}: results {run.results_state}"
            + (f", verdict {run.verdict}" if run.verdict else ", no verdict")
            + (", report saved" if run.report_key else ", no report")
            + "."
        )
