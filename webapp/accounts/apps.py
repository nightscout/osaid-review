import sys

from django.apps import AppConfig
from django.db.models.signals import post_migrate

# Commands that must work without any credentials: they do not serve requests
NO_STARTUP_CHECKS = {"check_config", "collectstatic", "makemigrations", "compilemessages"}


def _sync_grants(sender, **kwargs) -> None:
    from . import grants

    grants.sync()


class AccountsConfig(AppConfig):
    name = "accounts"

    def ready(self) -> None:
        from . import adapter  # noqa: F401  (connects its sign-in receiver)
        from .startup import verify

        # Each project's permission and its group, after every migrate (accounts.grants)
        post_migrate.connect(_sync_grants, sender=self)

        if sys.argv[1:2] and sys.argv[1] in NO_STARTUP_CHECKS:
            return
        verify()
