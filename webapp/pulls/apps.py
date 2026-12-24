from django.apps import AppConfig


def _sync_on_login(sender, request=None, **kwargs) -> None:
    """Someone signed in: sync the lists now rather than at the next interval, or, when their
    access is being checked again, once that is done."""
    from accounts import recheck

    from . import background

    if not recheck.started(request):
        background.wake()


class PullsConfig(AppConfig):
    name = "pulls"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        user_logged_in.connect(_sync_on_login, dispatch_uid="pulls-sync-on-login")
