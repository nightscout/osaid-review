"""Sign-in with GitHub (allauth, App A's user authorization), end to end against canned HTTP:
who gets in, what the session holds, and that the person's token is kept encrypted, briefly, and
only for what it is for."""

import json
import logging
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import responses
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from accounts import access, session_token
from github import GitHubUnavailable
from github.fixtures import FixtureGateway, Identity, simulate_outage
from tests.conftest import SHIPPED_FIXTURES
from tests.test_timing import lines

ACCESS_TOKEN = "ghu_THE_USERS_ACCESS_TOKEN_0123456789"
REFRESH_TOKEN = "ghr_THE_USERS_REFRESH_TOKEN_0123456789"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"


class RecordingGateway(FixtureGateway):
    """The fixtures, noting the token the permission rule is handed."""

    def repo_permission(self, full_name, login, user_token):
        self.tokens = [*getattr(self, "tokens", []), user_token]
        return super().repo_permission(full_name, login, user_token)


@pytest.fixture(autouse=True)
def _app_a(db, settings):
    """App A's sign-in credentials, as a deployment sets them (invented values)."""
    settings.SOCIALACCOUNT_PROVIDERS = {
        "github": {
            "APPS": [{"client_id": "Iv1.invented", "secret": "invented-secret"}],
            "SCOPE": [],
        }
    }


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def team_member(use_gateway):
    """A gateway that lets "example-dev" in (the team the first project names)."""
    return use_gateway(
        RecordingGateway.from_path(
            SHIPPED_FIXTURES,
            {
                "example-dev": Identity(teams={"nightscout/trio-codeowners"}),
                "other-dev": Identity(teams={"nightscout/trio-codeowners"}),
                "outsider": Identity(),
            },
        )
    )


# GitHub redirects to the callback, which is the "Signing in" page; it passes on to this one
FINISH = "/accounts/github/login/callback/finish/"


def github_says(
    mocked,
    login="example-dev",
    uid=4242,
    access_token=ACCESS_TOKEN,
    expires_in=28800,
    **profile,
):
    mocked.post(
        TOKEN_URL,
        json={
            "access_token": access_token,
            "refresh_token": REFRESH_TOKEN,
            "expires_in": expires_in,
            "refresh_token_expires_in": 15811200,
            "token_type": "bearer",
        },
    )
    mocked.get(
        USER_URL,
        json={
            "id": uid,
            "login": login,
            "name": "Example Developer",
            "email": "example-dev@example.org",
            "avatar_url": "https://avatars.example.org/u/4242",
            "bio": "writes things",
            "location": "Somewhere",
            **profile,
        },
    )


def go_to_github_and_back(client, code="a-code"):
    """The browser's two trips: the sign-in button, then GitHub's redirect to the callback."""
    start = client.post("/accounts/github/login/", {"process": "login"})
    assert start.status_code == 302
    target = urlsplit(start["Location"])
    assert target.netloc == "github.com" and target.path == "/login/oauth/authorize"
    query = parse_qs(target.query)
    assert query["redirect_uri"][0].endswith("/accounts/github/login/callback/")
    return client.get(FINISH, {"code": code, "state": query["state"][0]})


def sign_in(client, mocked, **kwargs):
    github_says(mocked, **kwargs)
    return go_to_github_and_back(client)


def signed_in(client) -> bool:
    return "_auth_user_id" in client.session


def stored_row(client) -> str:
    return Session.objects.get(session_key=client.session.session_key).session_data


# ---------------------------------------------------------------- the button


def test_the_sign_in_button_posts_to_githubs_login_and_the_gate_sends_people_there(client):
    gate = client.get("/runs/?x=1")
    assert gate.status_code == 302
    assert gate["Location"].startswith("/accounts/login/?next=")
    page = client.get(gate["Location"]).content.decode()
    assert '<form method="post" action="/accounts/github/login/">' in page
    assert "Sign in with GitHub" in page and "disabled" not in page


def test_the_login_page_is_open_to_the_gate_and_so_is_the_callback(client):
    assert client.get("/accounts/login/").status_code == 200
    assert client.get("/accounts/github/login/callback/").status_code == 200
    # an error on the callback is allauth's, not the gate's redirect to sign-in
    assert client.get(FINISH).status_code == 302


def test_githubs_redirect_shows_signing_in_and_passes_its_answer_on_unchanged(
    client, mocked, team_member
):
    github_says(mocked)
    start = client.post("/accounts/github/login/", {"process": "login"})
    state = parse_qs(urlsplit(start["Location"]).query)["state"][0]
    page = client.get("/accounts/github/login/callback/", {"code": "a-code", "state": state})
    assert page.status_code == 200 and not signed_in(client)
    assert "no-store" in page["Cache-Control"]
    body = page.content.decode()
    assert "Signing you in" in body
    finish = f"{FINISH}?code=a-code&amp;state={state}"
    assert f'<meta http-equiv="refresh" content="0;url={finish}">' in body
    assert f'<a href="{finish}">continue</a>' in body
    assert not mocked.calls  # nothing asked of GitHub until the browser moves on
    done = client.get(FINISH, {"code": "a-code", "state": state})
    assert done.status_code == 302 and signed_in(client)


def test_the_signing_in_page_escapes_what_it_passes_on(client):
    body = client.get('/accounts/github/login/callback/?code="><script>x</script>').content
    assert b"<script>x" not in body


def test_nothing_else_of_allauth_is_routed(client):
    for path in ("/accounts/signup/", "/accounts/password/reset/", "/accounts/email/"):
        assert client.get(path).status_code == 404
        assert client.post(path, {}).status_code == 404


def test_signing_in_by_get_does_not_start_anything(client):
    response = client.get("/accounts/github/login/")
    assert response.status_code == 200  # allauth's own confirmation page: nothing was sent
    assert "github.com/login/oauth" not in response.content.decode()


# ---------------------------------------------------------------- a successful sign-in


def test_a_person_who_passes_a_rule_is_signed_in_with_an_encrypted_token(
    client, mocked, team_member
):
    response = sign_in(client, mocked)
    assert response.status_code == 302 and response["Location"] == "/"
    assert signed_in(client)
    session = client.session
    record = session[session_token.SESSION_KEY]
    assert record["token"] != ACCESS_TOKEN
    dumped = json.dumps(dict(session.items()), default=str)
    for secret in (ACCESS_TOKEN, REFRESH_TOKEN):
        assert secret not in dumped
        assert secret not in stored_row(client)
        assert secret not in json.dumps(
            session.get_decoded() if hasattr(session, "get_decoded") else {}
        )
    assert session_token.load(session) == ACCESS_TOKEN
    # the page works, and the person is who GitHub says
    assert client.get("/strategies/").status_code == 200
    assert client.get("/strategies/").wsgi_request.user.get_username() == "example-dev"


def test_the_token_is_what_the_permission_rule_is_handed(client, mocked, team_member):
    sign_in(client, mocked)
    request = client.get("/strategies/").wsgi_request
    assert access.user_token(request) == ACCESS_TOKEN
    access.expire(request)
    client.get("/strategies/")
    assert set(team_member.tokens) == {ACCESS_TOKEN}


def test_allauth_stores_no_token_and_no_more_of_the_person_than_the_tool_uses(
    client, mocked, team_member, django_user_model
):
    sign_in(client, mocked)
    assert SocialToken.objects.count() == 0
    account = SocialAccount.objects.get()
    assert account.extra_data == {"id": 4242, "login": "example-dev"}
    user = django_user_model.objects.get()
    assert user.get_username() == "example-dev"
    assert user.email == "" and user.first_name == "" and user.last_name == ""
    assert not user.has_usable_password()


def test_what_a_sign_in_asks_github_is_timed_and_logs_no_secret(
    client, mocked, team_member, caplog
):
    with caplog.at_level(logging.INFO):
        sign_in(client, mocked)
    calls = lines(caplog, "github.requests")
    assert [(c["method"], c["path"], c["status"]) for c in calls] == [
        ("POST", "/login/oauth/access_token", "200"),
        ("GET", "/user", "200"),
    ]
    for secret in (ACCESS_TOKEN, REFRESH_TOKEN, "invented-secret", "a-code"):
        assert secret not in caplog.text


def test_the_refresh_token_is_discarded(client, mocked, team_member, monkeypatch):
    from allauth.socialaccount.providers.oauth2.views import OAuth2Adapter

    seen = {}
    original = OAuth2Adapter.parse_token

    def parse(self, data):
        token = original(self, data)
        seen["token"] = token
        assert token.token_secret == REFRESH_TOKEN  # it did arrive
        return token

    monkeypatch.setattr(OAuth2Adapter, "parse_token", parse)
    sign_in(client, mocked)
    assert seen["token"].token_secret == ""
    assert REFRESH_TOKEN not in json.dumps(dict(client.session.items()), default=str)


def session_left(client) -> timedelta:
    return client.session.get_expiry_date() - timezone.now()


def token_left(client) -> timedelta:
    expires = client.session[session_token.SESSION_KEY]["expires_at"]
    return timedelta(seconds=expires - timezone.now().timestamp())


def test_the_session_lasts_seven_days_and_the_token_only_its_own_life(client, mocked, team_member):
    sign_in(client, mocked, expires_in=3600)
    assert timedelta(days=6, hours=23) < session_left(client) <= timedelta(days=7)
    assert timedelta(minutes=55) < token_left(client) <= timedelta(hours=1)


def test_a_token_that_would_outlive_eight_hours_is_cut_to_eight(client, mocked, team_member):
    sign_in(client, mocked, expires_in=10 * 3600)
    assert timedelta(hours=7, minutes=55) < token_left(client) <= timedelta(hours=8)


def later(monkeypatch, **delta):
    """Move the token's clock on."""
    moment = timezone.now() + timedelta(**delta)
    monkeypatch.setattr(session_token, "now", moment.timestamp)


def test_a_person_stays_signed_in_after_their_token_expires(
    client, mocked, team_member, monkeypatch
):
    sign_in(client, mocked)
    later(monkeypatch, hours=9)
    page = client.get("/strategies/")
    assert page.status_code == 200 and signed_in(client)
    assert access.user_token(page.wsgi_request) is None


def test_signing_in_again_while_signed_in_brings_a_new_token_and_seven_more_days(
    client, mocked, team_member
):
    sign_in(client, mocked, access_token="ghu_FIRST")
    session = client.session
    session.set_expiry(timezone.now() + timedelta(days=1))
    session.save()
    mocked.reset()
    sign_in(client, mocked, access_token="ghu_SECOND")
    assert session_token.load(client.session) == "ghu_SECOND"
    assert session_left(client) > timedelta(days=6)


class OwnTokenOnly(RecordingGateway):
    """The App is not installed on LoopKit/LoopWorkspace: a permission there is told only to the
    person's own token."""

    def answers_permission(self, full_name):
        return full_name.lower() != "loopkit/loopworkspace"

    def repo_permission(self, full_name, login, user_token):
        if not self.answers_permission(full_name) and user_token is None:
            return "none"
        return super().repo_permission(full_name, login, user_token)


@pytest.fixture
def loop_maintainer(use_gateway):
    return use_gateway(
        OwnTokenOnly.from_path(
            SHIPPED_FIXTURES,
            {"example-dev": Identity(permissions={"LoopKit/LoopWorkspace": "write"})},
        )
    )


def test_access_only_their_token_could_read_is_not_lost_with_it(
    client, mocked, loop_maintainer, monkeypatch
):
    sign_in(client, mocked)
    assert allowed("example-dev") == ["loop"]
    later(monkeypatch, hours=9)
    access.expire(client.get("/strategies/").wsgi_request)
    assert client.get("/strategies/").status_code == 200  # read again, without the token
    assert allowed("example-dev") == ["loop"]


def test_someone_whose_access_only_a_sign_in_can_say_is_sent_to_sign_in_and_not_denied(
    client, mocked, loop_maintainer, monkeypatch
):
    from housekeeping.models import AccessDecision

    sign_in(client, mocked)
    later(monkeypatch, hours=9)
    AccessDecision.objects.all().delete()
    response = client.get("/runs/?x=1")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=%2Fruns%2F%3Fx%3D1"
    assert not signed_in(client)
    assert client.get(response["Location"]).status_code == 200  # and not back again


def test_the_session_does_not_slide_when_it_is_saved_again(client, mocked, team_member):
    sign_in(client, mocked, expires_in=3600)
    first = client.session.get_expiry_date()
    for _ in range(3):
        client.get("/strategies/")
    assert client.session.get_expiry_date() == first


def test_an_expired_token_is_not_handed_out(client, mocked, team_member, monkeypatch):
    sign_in(client, mocked, expires_in=3600)
    request = client.get("/strategies/").wsgi_request
    assert access.user_token(request) == ACCESS_TOKEN
    monkeypatch.setattr(session_token, "now", lambda: timezone.now().timestamp() + 3601)
    assert access.user_token(request) is None


def saved(login):
    from housekeeping.models import AccessDecision

    return AccessDecision.objects.get(login=login, kind="browser").decisions


def saved_exists(login):
    from housekeeping.models import AccessDecision

    return AccessDecision.objects.filter(login=login).exists()


def allowed(login):
    return [key for key, d in saved(login).items() if d["allowed"]]


def test_the_access_decided_at_sign_in_is_kept_so_nothing_is_asked_again(
    client, mocked, team_member
):
    sign_in(client, mocked)
    assert "trio" in allowed("example-dev")
    assert "access" not in client.session  # saved, not kept in the session


def test_the_page_after_sign_in_is_the_one_asked_for(client, mocked, team_member):
    github_says(mocked)
    start = client.post("/accounts/github/login/", {"process": "login", "next": "/runs/"})
    state = parse_qs(urlsplit(start["Location"]).query)["state"][0]
    done = client.get(FINISH, {"code": "c", "state": state})
    assert done["Location"] == "/runs/"


def test_signing_in_as_someone_else_replaces_the_token(client, mocked, team_member):
    sign_in(client, mocked, login="example-dev", uid=1, access_token="ghu_FIRSTPERSON")
    sign_in(client, mocked, login="other-dev", uid=2, access_token="ghu_SECONDPERSON")
    assert session_token.load(client.session) == "ghu_SECONDPERSON"
    assert allowed("other-dev") == ["trio"]
    assert "ghu_FIRSTPERSON" not in stored_row(client)


def test_a_person_who_renamed_on_github_keeps_their_account_under_the_new_name(
    client, mocked, team_member, django_user_model
):
    sign_in(client, mocked, login="example-dev", uid=7)
    client.post("/accounts/logout/")
    team_member.identities["renamed-dev"] = Identity(teams={"nightscout/trio-codeowners"})
    sign_in(client, mocked, login="renamed-dev", uid=7)
    assert django_user_model.objects.get().get_username() == "renamed-dev"
    assert allowed("renamed-dev") == ["trio"]


def test_a_name_is_never_two_people(client, mocked, team_member, django_user_model):
    old = django_user_model.objects.create(username="example-dev")  # an invented local user
    sign_in(client, mocked, login="example-dev", uid=9)
    new = client.get("/strategies/").wsgi_request.user
    assert new.get_username() == "example-dev" and new.pk != old.pk
    old.refresh_from_db()
    assert old.get_username() != "example-dev"


# ---------------------------------------------------------------- refusals


def test_a_person_who_passes_no_rule_is_refused_and_not_signed_in(client, mocked, team_member):
    response = sign_in(client, mocked, login="outsider", uid=5)
    assert response.status_code == 403
    assert "Access denied" in response.content.decode()
    assert not signed_in(client)
    assert session_token.SESSION_KEY not in client.session
    assert "access" not in client.session
    assert not saved_exists("outsider")
    assert client.get("/").status_code == 302  # still behind the gate


def test_with_github_down_the_person_gets_the_503_page_and_is_not_signed_in(
    client, mocked, team_member
):
    simulate_outage(True)
    response = sign_in(client, mocked)
    assert response.status_code == 503
    assert "Could not verify your access with GitHub" in response.content.decode()
    assert not signed_in(client)
    assert session_token.SESSION_KEY not in client.session


def test_github_down_while_signing_in_does_not_sign_out_anyone_else(
    client, mocked, team_member, django_user_model
):
    sign_in(client, mocked)
    assert signed_in(client)
    simulate_outage(True)
    response = go_to_github_and_back(client)  # the token and profile calls are mocked above
    assert response.status_code == 503
    assert signed_in(client)  # revoked nobody


def test_a_failure_talking_to_github_during_sign_in_is_the_503_page(client, mocked, team_member):
    mocked.post(TOKEN_URL, body=requests.ConnectionError("down"))
    response = go_to_github_and_back(client)
    assert response.status_code == 503 and not signed_in(client)


def test_a_cancelled_sign_in_goes_back_to_the_sign_in_page(client, team_member):
    start = client.post("/accounts/github/login/", {"process": "login"})
    state = parse_qs(urlsplit(start["Location"]).query)["state"][0]
    response = client.get(FINISH, {"error": "access_denied", "state": state})
    assert response.status_code == 302 and response["Location"] == "/accounts/login/"
    assert not signed_in(client)


def test_a_forged_state_does_not_sign_anyone_in(client, mocked, team_member):
    github_says(mocked)
    response = client.get(FINISH, {"code": "c", "state": "forged"})
    assert response.status_code == 302 and response["Location"] == "/accounts/login/"
    assert not signed_in(client)


def test_a_reply_with_no_login_is_refused(client, mocked, team_member):
    github_says(mocked, login=None)
    assert go_to_github_and_back(client).status_code == 403
    assert not signed_in(client)


# ---------------------------------------------------------------- sign-out


def test_signing_out_deletes_the_token_and_the_session(client, mocked, team_member):
    sign_in(client, mocked)
    key = client.session.session_key
    assert session_token.load(client.session) == ACCESS_TOKEN
    response = client.post("/accounts/logout/")
    assert response.status_code == 302
    assert not signed_in(client)
    assert session_token.SESSION_KEY not in client.session
    assert not Session.objects.filter(session_key=key).exists()
    assert not any(
        ACCESS_TOKEN in row for row in Session.objects.values_list("session_data", flat=True)
    )


def test_signing_out_is_a_post_with_a_csrf_token(db, mocked, team_member):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    assert strict.post("/accounts/logout/").status_code == 403
    assert strict.get("/accounts/logout/").status_code == 405  # never on a GET


# ---------------------------------------------------------------- no secret in logs or messages


def test_nothing_secret_is_logged_during_sign_in_or_sign_out(client, mocked, team_member, caplog):
    with caplog.at_level(logging.DEBUG):
        sign_in(client, mocked)
        client.get("/strategies/")
        client.post("/accounts/logout/")
        sign_in(client, mocked, login="outsider", uid=5)
    for secret in (ACCESS_TOKEN, REFRESH_TOKEN, "a-code"):
        assert secret not in caplog.text


# ---------------------------------------------------------------- the key


def test_the_session_key_must_be_set_and_well_formed(settings):
    settings.SESSION_TOKEN_KEY = ""
    with pytest.raises(ImproperlyConfigured, match="SESSION_TOKEN_KEY is not set"):
        session_token.fernet()
    settings.SESSION_TOKEN_KEY = "not-a-key-SUPERSECRETVALUE"
    with pytest.raises(ImproperlyConfigured) as error:
        session_token.fernet()
    assert "SESSION_TOKEN_KEY" in str(error.value) and "SUPERSECRETVALUE" not in str(error.value)


def test_a_token_made_under_another_key_is_not_read(settings):
    from cryptography.fernet import Fernet

    session = {}
    session_token.store(session, ACCESS_TOKEN, timezone.now() + timedelta(hours=1))
    assert session_token.load(session) == ACCESS_TOKEN
    settings.SESSION_TOKEN_KEY = Fernet.generate_key().decode()
    assert session_token.load(session) is None


def test_a_damaged_value_is_no_token(settings):
    for value in ("junk", {"token": 5}, {"v": 1, "token": "x", "expires_at": "soon"}, None):
        assert session_token.load({session_token.SESSION_KEY: value}) is None


def test_github_unavailable_is_what_the_access_check_raises_for_the_adapter(team_member):
    simulate_outage(True)
    with pytest.raises(GitHubUnavailable):
        access.decide_all(team_member, "example-dev", ACCESS_TOKEN)


# ---------------------------------------------------------------- allowed by an administrator


def _testers(project_key):
    from django.contrib.auth.models import Group

    from accounts import grants

    grants.sync()
    return Group.objects.filter(permissions=grants.permission(project_key)).order_by("pk")[0]


def test_a_person_an_administrator_added_beforehand_signs_in_as_that_user(
    client, mocked, team_member, django_user_model
):
    """ "outsider" passes no rule. An administrator added them by login and put them in a group:
    their first sign-in is let in by the group, and takes that user over."""
    waiting = django_user_model.objects.create(username="Outsider")
    waiting.groups.add(_testers("loop"))

    response = sign_in(client, mocked, login="outsider", uid=77)
    assert response.status_code == 302 and signed_in(client)
    user = django_user_model.objects.get()
    assert user.pk == waiting.pk and user.get_username() == "outsider"  # GitHub's spelling
    assert SocialAccount.objects.get().user_id == waiting.pk
    assert allowed("outsider") == ["loop"]
    assert saved("outsider")["loop"]["granted"] is True
    assert client.get("/strategies/").status_code == 200


def test_staff_made_beforehand_keep_it_when_they_first_sign_in(
    client, mocked, team_member, django_user_model
):
    from django.core.management import call_command

    call_command("make_admin", "example-dev")
    sign_in(client, mocked, login="example-dev", uid=4242)
    user = django_user_model.objects.get()
    assert user.is_staff and user.is_superuser
    assert client.get("/admin/").status_code == 200


def test_being_added_is_not_enough_without_a_group_or_a_rule(
    client, mocked, team_member, django_user_model
):
    django_user_model.objects.create(username="outsider")
    response = sign_in(client, mocked, login="outsider", uid=77)
    assert response.status_code == 403 and not signed_in(client)
    assert not SocialAccount.objects.exists()


def test_a_grant_lets_someone_back_in_after_github_stops_passing_them(
    client, mocked, team_member, django_user_model
):
    sign_in(client, mocked, login="example-dev", uid=7)
    client.post("/accounts/logout/")
    team_member.identities["example-dev"].teams.clear()
    assert sign_in(client, mocked, login="example-dev", uid=7).status_code == 403

    django_user_model.objects.get().groups.add(_testers("trio"))
    assert sign_in(client, mocked, login="example-dev", uid=7).status_code == 302
    assert allowed("example-dev") == ["trio"]


def test_a_user_who_already_signs_in_with_github_is_never_taken_over(
    client, mocked, team_member, django_user_model
):
    """The login now belongs to another GitHub account (a rename freed it). The user who signed
    in with the first account keeps their groups; the newcomer is a different user."""
    sign_in(client, mocked, login="example-dev", uid=7)
    client.post("/accounts/logout/")
    first = django_user_model.objects.get()
    first.groups.add(_testers("loop"))

    sign_in(client, mocked, login="example-dev", uid=8)
    newcomer = client.get("/strategies/").wsgi_request.user
    assert newcomer.pk != first.pk and not newcomer.groups.exists()
    assert allowed("example-dev") == ["trio"]  # their own team, and no more
