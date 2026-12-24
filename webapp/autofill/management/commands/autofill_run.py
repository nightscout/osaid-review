from django.core.management.base import BaseCommand, CommandError

from autofill.models import Autofill
from autofill.runner import run_autofill
from tasks import runner as tasks


class Command(BaseCommand):
    help = (
        "Run one queued autofill to its end (the Autofill button starts this in the background). "
        "Does nothing for one that is not queued."
    )

    def add_arguments(self, parser):
        parser.add_argument("autofill_id", type=int)

    def handle(self, *args, **options):
        number = options["autofill_id"]
        if not Autofill.objects.filter(pk=number).exists():
            raise CommandError(f"No autofill {number}.")
        run_autofill(number)
        tasks.sweep_safely()  # the place it had goes to the next one
        autofill = Autofill.objects.get(pk=number)
        said = f"Autofill {number}: {autofill.status}"
        self.stdout.write(f"{said}. {autofill.error}".strip() if autofill.error else said)
