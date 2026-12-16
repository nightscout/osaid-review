import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.urls import NoReverseMatch, reverse

from accounts.local_users import load_local_users

SWITCH = "/accounts/local/switch/"


def test_local_users_file_has_the_invented_users():
    users = {u.login: u for u in load_local_users()}
    assert len(users) >= 4
    assert {"example-dev", "another-example", "sample-contributor", "no-access-example"} <= set(
        users
    )
    assert users["example-dev"].teams == ("nightscout/trio-codeowners",)
    # every private repository the shipped config names, so this person sees every project
    permissions = users["example-dev"].permissions
    assert permissions["nightscout/nocturne"] == "read"
    for repo in (
        "Nascence-Biomed/rockit",
        "Nascence-Biomed/rockit-phone",
        "Nascence-Biomed/rockit-pebbleos",
        "Nascence-Biomed/example-archived",
        "open-source-aid/pump-tandem",
        "example-org/private-kit",
    ):
        assert permissions[repo] == "read", repo
    assert set(permissions.values()) == {"read"}
    assert users["another-example"].permissions == {"LoopKit/LoopWorkspace": "write"}
    assert users["no-access-example"].teams == ()


def test_first_local_user_is_signed_in_on_demand(local_client):
    first = load_local_users()[0].login
    assert not get_user_model().objects.filter(username=first).exists()
    response = local_client.get("/")
    assert response.status_code == 200
    user = get_user_model().objects.get(username=first)
    assert not user.has_usable_password()
    assert f"<span>{first}</span>" in response.content.decode()
    assert f"Signed in as {first}" in response.content.decode()


def test_the_switcher_changes_the_signed_in_user(local_client):
    first, second = (u.login for u in load_local_users()[:2])
    local_client.get("/")
    csrf = local_client.cookies["csrftoken"].value
    response = local_client.post(
        SWITCH, {"login": second, "next": "/runs/", "csrfmiddlewaretoken": csrf}
    )
    assert response.status_code == 302
    assert response["Location"] == "/runs/"
    page = local_client.get("/runs/").content.decode()
    assert f"<span>{second}</span>" in page
    assert f"<span>{first}</span>" not in page
    # Still the same choice on the next page
    assert f"<span>{second}</span>" in local_client.get("/").content.decode()


def test_the_switcher_does_not_redirect_off_site(local_client):
    local_client.get("/")
    csrf = local_client.cookies["csrftoken"].value
    response = local_client.post(
        SWITCH,
        {
            "login": load_local_users()[1].login,
            "next": "https://example.org/",
            "csrfmiddlewaretoken": csrf,
        },
    )
    assert response["Location"] == "/"


def test_the_switcher_refuses_an_unknown_login(local_client):
    first = load_local_users()[0].login
    local_client.get("/")
    csrf = local_client.cookies["csrftoken"].value
    response = local_client.post(SWITCH, {"login": "someone-else", "csrfmiddlewaretoken": csrf})
    assert response.status_code == 400
    assert not get_user_model().objects.filter(username="someone-else").exists()
    assert f"<span>{first}</span>" in local_client.get("/").content.decode()


def test_the_switcher_does_not_act_on_get(local_client):
    assert local_client.get(SWITCH, {"login": load_local_users()[1].login}).status_code == 405
    assert f"<span>{load_local_users()[0].login}</span>" in local_client.get("/").content.decode()


def test_the_switcher_needs_a_csrf_token(local_client):
    local_client.get("/")
    response = local_client.post(SWITCH, {"login": load_local_users()[1].login})
    assert response.status_code == 403


def test_the_switcher_is_not_routed_outside_local_mode(client):
    with pytest.raises(NoReverseMatch):
        reverse("local_switch")
    assert client.post(SWITCH).status_code == 404


def test_offline_has_the_strip_because_its_data_is_fake(local_client, local_mode):
    local_mode("offline")
    page = local_client.get("/").content.decode()
    assert 'class="strip strip-offline"' in page
    assert "Local: offline fixtures" in page


def test_live_read_has_no_strip_because_its_data_is_real(local_client, local_mode):
    local_mode("live-read")
    page = local_client.get("/").content.decode()
    assert 'class="strip' not in page and "Local:" not in page
    assert "starts real runs on real machines" not in page


def test_no_strip_and_no_switcher_outside_local_mode(client, django_user_model, gateway):
    user = django_user_model.objects.create_user("someone")
    client.force_login(user)
    page = client.get("/").content.decode()
    assert "Local:" not in page and 'class="strip' not in page
    assert 'class="switcher"' not in page
    assert "Signed in as someone" in page


def test_the_local_middleware_refuses_a_deployed_setup(settings):
    from accounts.local import LocalAutoLoginMiddleware

    settings.LOCAL_MODE = "offline"  # DEBUG is still off and the hosts are not local
    with pytest.raises(ImproperlyConfigured):
        LocalAutoLoginMiddleware(lambda request: None)
    settings.LOCAL_MODE = None
    with pytest.raises(ImproperlyConfigured):
        LocalAutoLoginMiddleware(lambda request: None)


def test_sign_out_clears_the_local_session(local_client):
    local_client.get("/")
    csrf = local_client.cookies["csrftoken"].value
    assert local_client.post("/accounts/logout/", {"csrfmiddlewaretoken": csrf}).status_code == 302
