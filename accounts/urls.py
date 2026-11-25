from django.conf import settings
from django.urls import path

from . import local, views

urlpatterns = [
    path("logout/", views.sign_out, name="logout"),
]

# The user switcher exists only in local mode
if settings.LOCAL_MODE:
    urlpatterns.append(path("local/switch/", local.switch_user, name="local_switch"))
