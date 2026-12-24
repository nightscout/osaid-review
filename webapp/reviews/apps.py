from django.apps import AppConfig


class ReviewsConfig(AppConfig):
    name = "reviews"

    def ready(self) -> None:
        from tasks.runner import TaskType, register

        from . import runner, system_checks  # noqa: F401  (registers the tools' warning)
        from .models import AgenticReview

        register(
            TaskType(
                kind=runner.KIND,
                model=AgenticReview,
                command="task_run",
                run=runner.run_review,
                stale_after=runner.STALE_AFTER,
                stopped=runner.STOPPED,
                order=1,  # after autofills, whose person waits at the form
            )
        )
