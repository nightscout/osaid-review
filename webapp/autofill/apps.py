from django.apps import AppConfig


class AutofillConfig(AppConfig):
    name = "autofill"

    def ready(self) -> None:
        from tasks.runner import TaskType, register

        from . import runner
        from .models import Autofill

        register(
            TaskType(
                kind=runner.KIND,
                model=Autofill,
                command="autofill_run",
                run=runner.run_autofill,
                stale_after=runner.STALE_AFTER,
                stopped=runner.STOPPED,
            )
        )
