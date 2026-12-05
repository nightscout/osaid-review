from django.urls import re_path

from . import views

PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    re_path(PR + r"review/$", views.review, name="pull_review"),
    re_path(PR + r"review/(?P<review_id>[0-9]+)/record\.md$", views.record, name="review_record"),
]
