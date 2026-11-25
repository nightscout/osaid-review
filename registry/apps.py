import sys

from django.apps import AppConfig


class RegistryConfig(AppConfig):
    name = "registry"

    def ready(self) -> None:
        # The shipped drivers and adapters register themselves on import, and the config is
        # checked against them, so they come first.
        import adapters  # noqa: F401
        import drivers  # noqa: F401

        from .store import get_registry

        # A bad config stops start-up. check_config is the exception, so it can print
        # the problems itself.
        if sys.argv[1:2] != ["check_config"]:
            get_registry()
