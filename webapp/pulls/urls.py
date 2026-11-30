from django.urls import path, re_path

from . import pr_views, views
from .render.media import media_proxy

# One pull request's page, in tabs, under its repository and number
PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    path("", views.pull_list, name="pulls"),
    path("p/<str:key>/", views.pull_list, name="pulls"),
    re_path(PR + r"$", pr_views.overview, name="pull"),
    re_path(PR + r"commits/$", pr_views.commits, name="pull_commits"),
    re_path(PR + r"commits/(?P<sha>[0-9a-f]{7,40})/$", pr_views.commit, name="pull_commit"),
    re_path(PR + r"checks/$", pr_views.checks, name="pull_checks"),
    re_path(PR + r"files/$", pr_views.files, name="pull_files"),
    re_path(PR + r"testing/$", pr_views.testing, name="pull_testing"),
    re_path(PR + r"testing/new/$", pr_views.testing_new, name="pull_testing_new"),
    path("mine/", views.mine, name="mine"),
    path("search/", views.search, name="search"),
    # Images and videos from pull request text, behind the sign-in gate like every page
    path("media/", media_proxy, name="media"),
]
