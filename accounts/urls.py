from django.conf import settings
from django.urls import path

from . import local, views

urlpatterns = [
    path("login/", views.sign_in, name="login"),
    path("logout/", views.sign_out, name="logout"),
]

# The user switcher and the simulated GitHub outage exist only in local mode
if settings.LOCAL_MODE:
    urlpatterns += [
        path("local/switch/", local.switch_user, name="local_switch"),
        path("local/outage/", local.set_outage, name="local_outage"),
    ]
