from django.core.management.base import BaseCommand, CommandError

from housekeeping import run as housekeeping


class Command(BaseCommand):
    help = (
        "Ask GitHub where the Apps are installed, which repositories each project covers (its "
        "root's .gitmodules, or its root's owner's repositories) and whether App A's home "
        "installation reads public repositories, save it as the truth the app reads, and "
        "delete expired sessions. Every 6 hours, and once per deploy."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "step",
            nargs="*",
            choices=[name for name, _ in housekeeping.STEPS],
            help="default: every step",
        )

    def handle(self, *args, **options):
        record, succeeded = housekeeping.run(options["step"] or None)
        for step in record.steps:
            mark = "ok" if step["ok"] else "FAILED"
            self.stdout.write(
                f"{step['step']}: {mark} in {step['seconds']:.1f} s: {step['detail']}"
            )
        if not succeeded:
            raise CommandError("a step failed for a reason other than GitHub (see the log)")
