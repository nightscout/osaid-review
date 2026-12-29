"""The logo as the app's icon: served to everyone and linked from every frame a page is in."""

import pytest
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string

SIZES = ("32", "64", "128", "180", "256", "full")


@pytest.mark.parametrize("size", SIZES)
def test_each_size_is_a_static_file(size):
    assert finders.find(f"img/logo-{size}.png")
    assert finders.find(f"img/logo-dark-{size}.png")


def test_the_tab_icons_are_the_ones_drawn_for_small_sizes():
    html = render_to_string("partials/icons.html")
    for size in ("16", "32", "48", "64"):
        assert finders.find(f"img/favicon-{size}.png")
        assert f'sizes="{size}x{size}" href="/static/img/favicon-{size}.png"' in html
    assert html.count('rel="icon"') == 4


@pytest.mark.django_db
def test_favicon_ico_answers_signed_out(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 302
    assert response["Location"] == "/static/img/favicon-32.png"


@pytest.mark.parametrize(
    "template",
    [
        "accounts/sign_in.html",
        "accounts/signing_in.html",
        "accounts/denied.html",
        "accounts/unavailable.html",
        "accounts/sign_in_again.html",
        "socialaccount/login_cancelled.html",
        "socialaccount/authentication_error.html",
    ],
)
def test_sign_in_pages_show_the_logo_and_link_the_icon(template):
    html = render_to_string(template)
    assert 'class="sign-logo"' in html
    assert 'rel="icon"' in html and 'rel="apple-touch-icon"' in html


def test_public_pages_link_the_icon():
    assert 'rel="icon"' in render_to_string("public/base.html", {"pr": {}})
