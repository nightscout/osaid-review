from django.core.management.base import BaseCommand, CommandError

from tasks import runner


class Command(BaseCommand):
    help = (
        "Run one queued background task (an agentic review, say) to its end; the page that asked "
        "for it starts this. Does nothing for one that is not queued."
    )

    def add_arguments(self, parser):
        parser.add_argument("kind")
        parser.add_argument("task_id", type=int)

    def handle(self, *args, **options):
        if options["kind"] not in runner.kinds():
            raise CommandError(f"No task type {options['kind']!r}: {', '.join(runner.kinds())}.")
        task_type = runner.get(options["kind"])
        number = options["task_id"]
        if not task_type.model.objects.filter(pk=number).exists():
            raise CommandError(f"No {task_type.kind} {number}.")
        task_type.run(number)
        runner.sweep_safely()  # the place it had goes to the next one
        row = task_type.model.objects.get(pk=number)
        said = f"{task_type.kind} {number}: {row.status}"
        self.stdout.write(f"{said}. {row.error}".strip() if row.error else said)
