from django.core.management.base import BaseCommand

from accounts import grants


class Command(BaseCommand):
    help = (
        'Make each project\'s "Can start <Project> tests" permission, and a "<Project> testers" '
        "group that carries it when no group does (idempotent; migrate does the same). "
        "Membership is managed in the admin."
    )

    def handle(self, *args, **options):
        made = grants.sync()
        for item in made:
            self.stdout.write(f"Made {item}.")
        if not made:
            self.stdout.write("Nothing to make: every project has its permission and a group.")
