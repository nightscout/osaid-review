from django.urls import path, re_path

from . import views

PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    re_path(PR + r"test/$", views.confirm, name="test"),
    re_path(PR + r"test/start/$", views.start, name="test_start"),
    path("runs/<int:run_id>/", views.run_page, name="run"),
]
