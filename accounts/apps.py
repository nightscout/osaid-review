import sys

from django.apps import AppConfig

# Commands that must work without any credentials: they do not serve requests
NO_STARTUP_CHECKS = {"check_config", "collectstatic", "makemigrations", "compilemessages"}


class AccountsConfig(AppConfig):
    name = "accounts"

    def ready(self) -> None:
        from . import adapter  # noqa: F401  (connects its sign-in receiver)
        from .startup import verify

        if sys.argv[1:2] and sys.argv[1] in NO_STARTUP_CHECKS:
            return
        verify()
