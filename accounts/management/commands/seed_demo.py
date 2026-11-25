from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Load the invented demo data (idempotent). Later milestones add to it."

    def handle(self, *args, **options):
        self.stdout.write("Nothing to seed yet.")
