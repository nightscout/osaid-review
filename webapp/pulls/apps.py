from django.apps import AppConfig


class PullsConfig(AppConfig):
    name = "pulls"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        from . import background

        # Someone signed in: sync the lists now rather than at the next interval
        user_logged_in.connect(
            lambda **kwargs: background.wake(), weak=False, dispatch_uid="pulls-sync-on-login"
        )
