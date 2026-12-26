from django.urls import re_path

from . import views

UUID = r"(?P<run_uuid>[0-9a-f]{64})"
RUN = r"^public/runs/" + UUID
REVIEW = r"^public/reviews/" + UUID

urlpatterns = [
    re_path(RUN + r"/?$", views.run, name="public_run"),
    re_path(RUN + r"/report$", views.report, name="public_report"),
    re_path(REVIEW + r"/?$", views.review, name="public_review"),
]
