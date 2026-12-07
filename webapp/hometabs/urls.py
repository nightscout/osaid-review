from django.urls import path

from . import views

urlpatterns = [
    path("tabs/", views.edit, name="tabs_edit"),
]
