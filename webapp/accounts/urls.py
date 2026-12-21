from django.conf import settings
from django.urls import include, path

from github.personal import signs_in_as_gh
from osaid_review.localmode import AUTO_SIGN_IN_MODES

from . import local, views

urlpatterns = [
    # The sign-in page also answers to the names allauth looks up
    path("login/", views.sign_in, name="login"),
    path("login/", views.sign_in, name="account_login"),
    path("logout/", views.sign_out, name="logout"),
    path("logout/", views.sign_out, name="account_logout"),
]

if settings.LOCAL_MODE in AUTO_SIGN_IN_MODES:
    # The user switcher and the simulated GitHub outage exist only with automatic sign-in as
    # the invented people. Signed in as the GitHub CLI's account there is nobody to switch to,
    # and the outage is simulated only in the invented GitHub.
    if not signs_in_as_gh():
        urlpatterns += [
            path("local/switch/", local.switch_user, name="local_switch"),
            path("local/outage/", local.set_outage, name="local_outage"),
        ]
else:
    # Sign-in with GitHub (a deployment, and the real-sign-in local mode): the GitHub provider's
    # login and callback, and allauth's pages for a cancelled or failed sign-in. Nothing else
    # of allauth is routed: no password, signup, email or social-connection pages.
    from allauth.socialaccount.providers.github.views import oauth2_callback

    urlpatterns += [
        # GitHub's redirect lands on a page that says "Signing in" and goes straight on to the
        # real callback, which can take seconds. The address GitHub knows stays the same.
        path("github/login/callback/", views.signing_in, name="github_callback"),
        path("github/login/callback/finish/", oauth2_callback, name="github_callback_finish"),
        path("", include("allauth.socialaccount.providers.github.urls")),
        path("3rdparty/", include("allauth.socialaccount.urls")),
    ]
