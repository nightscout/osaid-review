"""GitHub's addresses (pulls.github_paths). Included last in the root urls.py."""

from django.urls import re_path

from .github_paths import NUMBER, OWNER, REPO, pull, pulls

urlpatterns = [
    re_path(rf"^{OWNER}/{REPO}/pull/{NUMBER}(?P<rest>/.*)?$", pull, name="github_pull"),
    re_path(rf"^{OWNER}/{REPO}/pulls/?$", pulls, name="github_pulls"),
    re_path(rf"^{OWNER}/{REPO}/?$", pulls, name="github_repo"),
]
