from django.urls import path

from . import views

urlpatterns = [
    path("tabs/", views.edit, name="tabs_edit"),
    path("tabs/yours/", views.choose_yours, name="yours_choose"),
]
