from django.urls import re_path

from . import views

RUN = r"^public/runs/(?P<run_uuid>[0-9a-f]{64})"

urlpatterns = [
    re_path(RUN + r"/?$", views.run, name="public_run"),
    re_path(RUN + r"/report$", views.report, name="public_report"),
]
