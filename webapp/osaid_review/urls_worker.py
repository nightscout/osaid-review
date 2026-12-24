"""All the worker container answers (TASK_WORKER, tasks.worker)."""

from django.urls import path

from tasks import worker

from . import views

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("_worker/run", worker.run, name="worker_run"),
]
