from django.urls import re_path

from . import views

PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    re_path(PR + r"testing/autofill/$", views.start, name="autofill_start"),
    re_path(PR + r"testing/autofill/(?P<autofill_id>[0-9]+)/$", views.page, name="autofill"),
]
