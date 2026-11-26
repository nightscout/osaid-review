from django.urls import path, re_path

from . import views
from .render.media import media_proxy

urlpatterns = [
    path("", views.pull_list, name="pulls"),
    path("p/<str:key>/", views.pull_list, name="pulls"),
    re_path(
        r"^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/$",
        views.pull_page,
        name="pull",
    ),
    path("mine/", views.mine, name="mine"),
    path("search/", views.search, name="search"),
    # Images and videos from pull request text, behind the sign-in gate like every page
    path("media/", media_proxy, name="media"),
]
