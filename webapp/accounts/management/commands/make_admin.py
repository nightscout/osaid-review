from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.adapter import LOGIN


class Command(BaseCommand):
    help = (
        "Make a person an administrator (staff and superuser: all of /admin/), by GitHub login, "
        "or with --revoke take that away. The first administrator is made this way; they can "
        "make the others in the admin. A person who has never signed in is added, and is "
        "recognised by their login the first time they sign in with GitHub. Being an "
        "administrator lets nobody past the sign-in check or start a test: that still takes a "
        "project's access rule, or a group in the admin."
    )

    def add_arguments(self, parser):
        parser.add_argument("login", help="the person's GitHub login")
        parser.add_argument("--revoke", action="store_true", help="make them an ordinary user")

    def handle(self, *args, login: str, revoke: bool, **options):
        if not LOGIN.fullmatch(login):
            raise CommandError(f"{login!r} is not a GitHub login.")
        users = get_user_model().objects
        user = users.filter(username__iexact=login).first()
        if user is None:
            if revoke:
                raise CommandError(f"There is no user {login}.")
            user = users.create(username=login)
            user.set_unusable_password()
            self.stdout.write(f"Added {login}: they have not signed in yet.")
        user.is_staff = user.is_superuser = not revoke
        user.save()
        self.stdout.write(
            f"{user.username} is no longer an administrator."
            if revoke
            else f"{user.username} is an administrator."
        )
