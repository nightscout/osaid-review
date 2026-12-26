from django.urls import path, re_path

from . import assign, pr_views, views
from .render.media import media_proxy

# One pull request's page, in tabs, under its repository and number
PR = r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/"

urlpatterns = [
    # The home page opens on the tab the person chose (Your projects unless they changed it).
    # Your projects are also at /mine/, every project at /all/, each project at /p/<key>/ and
    # each of the person's own groups at /g/<number>/
    path("", views.home, name="pulls"),
    path("mine/", views.mine, name="mine"),
    path("all/", views.pull_list, name="pulls_all"),
    path("p/<str:key>/", views.pull_list, name="pulls"),
    path("g/<int:number>/", views.group_list, name="pulls_group"),
    re_path(PR + r"$", pr_views.overview, name="pull"),
    re_path(PR + r"commits/$", pr_views.commits, name="pull_commits"),
    re_path(PR + r"commits/(?P<sha>[0-9a-f]{7,40})/$", pr_views.commit, name="pull_commit"),
    re_path(PR + r"checks/$", pr_views.checks, name="pull_checks"),
    # What the Checks tab and the side rail fetch after they are drawn (pulls.rail, checks_view)
    re_path(PR + r"checks/detail/$", pr_views.check_detail, name="pull_check_detail"),
    re_path(PR + r"rail-checks/$", pr_views.rail_checks, name="pull_rail_checks"),
    re_path(PR + r"files/$", pr_views.files, name="pull_files"),
    re_path(PR + r"assignees/$", assign.assignees, name="pull_assignees"),
    re_path(PR + r"testing/$", pr_views.testing, name="pull_testing"),
    re_path(PR + r"testing/new/$", pr_views.testing_new, name="pull_testing_new"),
    # What the heading asks while it says it is checking GitHub (pulls.pagerefresh)
    re_path(PR + r"sync/$", pr_views.sync_state, name="pull_sync"),
    path("search/", views.search, name="search"),
    # Images and videos from pull request text, behind the sign-in gate like every page
    path("media/", media_proxy, name="media"),
]
