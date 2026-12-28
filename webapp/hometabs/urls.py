from django.urls import path

from . import views

urlpatterns = [
    path("tabs/", views.edit, name="tabs_edit"),
    path("tabs/yours/", views.choose_yours, name="yours_choose"),
    path("tabs/repos/", views.choose_repos, name="tab_repos"),
]
