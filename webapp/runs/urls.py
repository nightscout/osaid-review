from django.urls import path, re_path

from . import views

PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    re_path(PR + r"test/$", views.confirm, name="test"),
    re_path(PR + r"test/start/$", views.start, name="test_start"),
    path("runs/", views.run_list, name="runs"),
    path("runs/<int:run_id>/", views.run_page, name="run"),
    path("runs/<int:run_id>/status.json", views.run_status, name="run_status"),
    path("runs/<int:run_id>/cancel/", views.run_cancel, name="run_cancel"),
    path("runs/<int:run_id>/comment/", views.run_comment, name="run_comment"),
    path("runs/<int:run_id>/report", views.run_report, name="run_report"),
]
