"""Personal API tokens: the page that makes, lists and revokes them, how a token is kept and
checked, and that a token is its owner to every check after the gate, exactly as a session is:
each write endpoint, its refusals, and the GitHub access check. The invented GitHub and the
stand-in drivers only: nothing real starts."""

import hashlib
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from accounts import access
from autofill import backends, runner
from autofill.models import FAILED, Autofill
from github.fixtures import Identity
from runs.models import AuditEvent, TestRun
from tests.autofill_helpers import person
from tests.follow_helpers import make_run, scripted
from tests.pulls_helpers import body, post
from tests.runs_helpers import DEPLOYED
from tests.test_api_writes import TANDEM, TRIO, dispatched  # noqa: F401  (a fixture)
from tests.test_runs_live_checks import NOT_IN_TEAM, Changing
from tokens import issue
from tokens.models import READ, WRITE, ApiToken

API = "/api/v1/"
TEAM = "nightscout/trio-codeowners"
DEMO = {**TANDEM, "project": "demo", "strategy": "s"}


def bearer(secret: str) -> dict:
    return {"HTTP_AUTHORIZATION": f"Bearer {secret}"}


def call(client, method: str, path: str, secret: str, data=None):
    send = getattr(client, method)
    if method == "get":
        return send(API + path, **bearer(secret))
    return send(API + path, data or {}, content_type="application/json", **bearer(secret))


def made(user, *, days=90, scope=WRITE, name="script") -> tuple[ApiToken, str]:
    return issue.make(user, name, days, scope)


# ---------------------------------------------------------------- how a token is made and kept


def test_a_token_is_long_random_prefixed_and_only_its_hash_is_kept(db):
    token, secret = made(person("someone"))
    assert secret.startswith("osr_") and len(secret) >= 4 + 43
    assert token.digest == hashlib.sha256(secret.encode()).hexdigest()
    assert token.prefix == secret[:10]
    # the secret is nowhere in the row
    row = ApiToken.objects.filter(pk=token.pk).values().get()
    assert not any(secret in str(value) for value in row.values())
    other, second = made(person("someone"))
    assert second != secret and other.digest != token.digest


@pytest.mark.parametrize(
    ("name", "days", "scope"),
    [("", 90, WRITE), ("x" * 101, 90, WRITE), ("ok", 7, WRITE), ("ok", 0, WRITE), ("ok", 90, "x")],
)
def test_only_the_names_lives_and_scopes_the_page_offers(db, name, days, scope):
    with pytest.raises(ValueError):
        issue.make(person("someone"), name, days, scope)
    assert not ApiToken.objects.exists()


def test_find_takes_only_an_active_token(db):
    token, secret = made(person("someone"))
    assert issue.find(secret) == token
    for wrong in ("", "osr_", "osr_nope", secret + "x", secret.upper(), "ghp_" + secret[4:]):
        with pytest.raises(issue.Refused):
            issue.find(wrong)
    ApiToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(issue.Refused, match="expired"):
        issue.find(secret)
    ApiToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() + timedelta(days=1))
    issue.revoke(token)
    with pytest.raises(issue.Refused, match="not valid"):
        issue.find(secret)


# ---------------------------------------------------------------- the page


PAGE = "/tokens/"


def test_the_page_needs_a_browser_session_not_a_token(client, db):
    _, secret = made(person("someone"))
    response = client.get(PAGE, **bearer(secret))
    assert response.status_code == 302 and response["Location"].startswith("/accounts/login/")
    response = client.post(PAGE, {"name": "minted", "days": 90, "scope": WRITE}, **bearer(secret))
    assert response.status_code == 302
    assert ApiToken.objects.count() == 1  # a token cannot make another


def test_the_header_links_the_page(local_client):
    assert f'<a href="{PAGE}" class="app-tokens">API tokens</a>' in body(local_client.get("/"))


def test_making_a_token_shows_it_once(local_client):
    response = post(local_client, PAGE, name="laptop script", days="30", scope=READ)
    assert response.status_code == 200
    html = body(response)
    token = ApiToken.objects.get()
    secret = html.split('id="token-secret">')[1].split("<")[0]
    assert issue.find(secret) == token
    assert "It is shown only this once" in html and 'data-copy="#token-secret"' in html
    assert (token.name, token.scope, token.user.username) == ("laptop script", READ, "example-dev")
    assert timedelta(days=29) < token.expires_at - timezone.now() <= timedelta(days=30)
    # never again
    again = body(local_client.get(PAGE))
    assert secret not in again and token.prefix + "…" in again and "laptop script" in again
    [event] = AuditEvent.objects.filter(action="token_created")
    assert event.login == "example-dev" and event.inputs["prefix"] == token.prefix
    assert secret not in str(event.inputs) + event.detail


def test_making_a_token_needs_the_csrf_token_and_takes_only_what_the_page_offers(local_client):
    assert local_client.post(PAGE, {"name": "x", "days": "90", "scope": WRITE}).status_code == 403
    response = post(local_client, PAGE, name="x", days="7", scope=WRITE)
    assert response.status_code == 400 and "A life of 30, 90, 365 days." in body(response)
    assert post(local_client, PAGE, name="", days="90", scope=WRITE).status_code == 400
    assert post(local_client, PAGE, name="x", days="ninety", scope=WRITE).status_code == 400
    assert not ApiToken.objects.exists()


def test_the_page_lists_only_your_own_and_you_revoke_only_your_own(local_client):
    theirs, _ = made(person("another-example"), name="their script")
    post(local_client, PAGE, name="mine", days="90", scope=WRITE)
    mine = ApiToken.objects.get(name="mine")
    html = body(local_client.get(PAGE))
    assert "mine" in html and "their script" not in html
    assert post(local_client, f"{PAGE}{theirs.pk}/revoke/").status_code == 404
    response = post(local_client, f"{PAGE}{mine.pk}/revoke/")
    assert response.status_code == 302 and response["Location"] == PAGE
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.revoked_at is not None and theirs.revoked_at is None
    assert ">Revoked<" in body(local_client.get(PAGE))
    [event] = AuditEvent.objects.filter(action="token_revoked")
    assert event.inputs["token"] == mine.pk and event.login == "example-dev"


# ---------------------------------------------------------------- a token at the gate, deployed


@pytest.fixture
def gw(use_gateway):
    from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES

    return use_gateway(
        Changing.from_path(
            SHIPPED_FIXTURES, {"someone": Identity(teams={TEAM})}, pulls_path=SHIPPED_PULL_FIXTURES
        )
    )


@pytest.fixture
def script(gw, use_registry, django_user_model):
    """A script with someone's token (they are in the demo project's team), and no session: a
    client that would enforce CSRF if anything asked for it."""
    use_registry(DEPLOYED)
    user = django_user_model.objects.create(username="someone")
    token, secret = made(user)
    client = Client(enforce_csrf_checks=True)
    client.secret = secret
    client.token = token
    return client


def test_a_token_is_its_owner_with_no_session(script):
    response = call(script, "get", "me/", script.secret)
    assert response.status_code == 200 and response.json()["login"] == "someone"
    assert "sessionid" not in response.cookies  # nothing is kept in a session for it


@pytest.mark.parametrize(
    "header",
    ["Bearer osr_nope", "Bearer nope", "Bearer ", "bearer osr_x"],
)
def test_a_token_that_is_not_valid_is_a_401_never_nobody(script, header):
    response = script.get(API + "me/", HTTP_AUTHORIZATION=header)
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_token"
    assert 'error="invalid_token"' in response["WWW-Authenticate"]


def test_an_expired_or_revoked_token_is_a_401(script):
    ApiToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    response = call(script, "get", "me/", script.secret)
    assert response.status_code == 401 and "expired" in response.json()["detail"]
    ApiToken.objects.update(expires_at=timezone.now() + timedelta(days=1))
    issue.revoke(script.token)
    assert call(script, "get", "me/", script.secret).status_code == 401


def test_a_bad_token_beside_a_good_session_is_still_a_401(script, django_user_model):
    script.force_login(django_user_model.objects.get(username="someone"))
    assert script.get(API + "me/").status_code == 200  # the session alone
    response = script.get(API + "me/", HTTP_AUTHORIZATION="Bearer osr_nope")
    assert response.status_code == 401  # not the session instead


def test_last_used_is_recorded_at_most_once_a_minute(script, monkeypatch):
    assert script.token.last_used_at is None
    call(script, "get", "me/", script.secret)
    first = ApiToken.objects.get().last_used_at
    assert first is not None
    call(script, "get", "me/", script.secret)
    assert ApiToken.objects.get().last_used_at == first
    later = timezone.now() + timedelta(seconds=61)
    monkeypatch.setattr(issue.timezone, "now", lambda: later)
    call(script, "get", "me/", script.secret)
    assert ApiToken.objects.get().last_used_at == later


def test_the_access_check_is_saved_for_tokens_and_read_again_by_housekeeping(script, gw):
    from housekeeping.models import AccessDecision

    call(script, "get", "me/", script.secret)
    row = AccessDecision.objects.get(login="someone", kind="app")
    assert [key for key, d in row.decisions.items() if d["allowed"]] == ["demo"]
    gw.asked.clear()
    call(script, "get", "me/", script.secret)
    assert gw.asked == []  # saved: not asked again
    gw.identities["someone"].teams.clear()  # taken out of the team
    assert call(script, "get", "me/", script.secret).status_code == 200  # as a session would
    access.refresh_everyone()  # housekeeping
    response = call(script, "get", "me/", script.secret)
    assert response.status_code == 403 and response.json()["code"] == "access_denied"


def test_a_token_request_never_uses_a_github_token_from_a_session(rf, db):
    from accounts import session_token

    request = rf.get("/api/v1/me/")
    request.session = {}
    session_token.store(
        request.session, "gho_from_the_browser", timezone.now() + timedelta(hours=1)
    )
    assert access.user_token(request) == "gho_from_the_browser"
    request.api_token = object()
    assert access.user_token(request) is None


def test_a_repository_permission_only_a_sign_in_can_confirm_says_so(script, gw, use_registry):
    """Where the App is not installed on the repository, GitHub tells a permission only to the
    person's own token, which a token request does not have: it is a no, with the reason."""
    use_registry(
        DEPLOYED.replace(
            'access = [{ team = "nightscout/trio-codeowners" }]',
            'access = [{ permission = "write" }]',
        )
    )
    gw.identities["someone"].permissions["nightscout/trio"] = "write"
    seen = []
    real = gw.repo_permission

    def needs_the_person(full_name, login, user_token):
        seen.append(user_token)
        return real(full_name, login, user_token) if user_token else "none"

    gw.repo_permission = needs_the_person
    response = call(script, "get", "me/", script.secret)
    assert response.status_code == 403 and seen == [None]
    from django.test import RequestFactory

    request = RequestFactory().get("/api/v1/me/")
    request.user, request.api_token = script.token.user, script.token
    reason = access.project_decisions(request)["demo"].reason
    assert "only a browser session can confirm your access" in reason
    assert "where the App is not installed on nightscout/Trio" in reason


# ---------------------------------------------------------------- CSRF and scope


def test_a_token_write_needs_no_csrf_token(script, dispatched):  # noqa: F811
    response = call(script, "post", "runs/", script.secret, {**DEMO, "confirm": True})
    assert response.status_code == 201, response.content
    assert len(dispatched) == 1


def test_a_read_only_token_reads_and_writes_nothing(script, gw, dispatched):  # noqa: F811
    _, secret = made(script.token.user, scope=READ, name="reader")
    assert call(script, "get", "runs/", secret).status_code == 200
    for path, data in (
        ("runs/", {**DEMO, "confirm": True}),
        ("runs/preview/", DEMO),
        ("autofills/", DEMO),
        ("pulls/refresh/", {}),
    ):
        response = call(script, "post", path, secret, data)
        assert response.status_code == 403, path
        assert response.json()["code"] == "read_only_token"
    assert not TestRun.objects.exists() and dispatched == []


# ---------------------------------------------------------------- every write, as a session


def test_a_start_with_a_token_is_on_record_with_the_token(script, gw, dispatched):  # noqa: F811
    data = call(script, "post", "runs/", script.secret, {**DEMO, "confirm": True}).json()
    run = TestRun.objects.get()
    assert data["id"] == run.pk and run.via_token == script.token
    assert run.requested_login == "someone"
    assert AuditEvent.objects.get(action="start").via_token == script.token
    assert gw.asked == [("team", TEAM, "someone")] * 2  # the gate's check, then the start's own


def test_a_start_with_a_token_rechecks_access_as_a_session_does(script, gw, dispatched):  # noqa: F811
    call(script, "get", "me/", script.secret)  # the gate's copy, kept on the token
    gw.identities["someone"].teams.clear()
    preview = call(script, "post", "runs/preview/", script.secret, DEMO)
    assert preview.status_code == 200  # the confirm step goes by the copy, as on the page
    response = call(script, "post", "runs/", script.secret, {**DEMO, "confirm": True})
    assert response.status_code == 403 and response.json()["detail"].startswith(NOT_IN_TEAM)
    assert not TestRun.objects.exists() and dispatched == []
    event = AuditEvent.objects.get(action="start_refused")
    assert event.via_token == script.token


def test_a_duplicate_with_a_token_is_a_409(script, dispatched):  # noqa: F811
    first = call(script, "post", "runs/", script.secret, {**DEMO, "confirm": True}).json()
    response = call(script, "post", "runs/", script.secret, {**DEMO, "confirm": True})
    assert response.status_code == 409 and response.json()["duplicate"]["id"] == first["id"]


def test_values_that_do_not_fit_with_a_token_are_a_400(script, dispatched):  # noqa: F811
    response = call(
        script,
        "post",
        "runs/",
        script.secret,
        {**DEMO, "confirm": True, "values": {"note": "x" * 51}},
    )
    assert response.status_code == 400 and response.json()["code"] == "invalid_values"


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


def test_cancel_with_a_token_is_on_record_with_it_and_others_runs_are_refused(script, fake_pair):
    driver, _ = fake_pair
    me = script.token.user
    run = make_run(me, state="in_progress", project_key="demo", strategy_key="s")
    theirs = make_run(person("another"), state="in_progress", project_key="demo", strategy_key="s")
    response = call(script, "post", f"runs/{theirs.pk}/cancel/", script.secret)
    assert response.status_code == 403
    response = call(script, "post", f"runs/{run.pk}/cancel/", script.secret)
    assert response.status_code == 200 and driver.count("cancel") == 1
    assert AuditEvent.objects.get(action="cancel").via_token == script.token


@pytest.fixture
def spawned(settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path
    settings.AUTOFILL_BACKEND = "fake"
    monkeypatch.setattr(backends, "_pause", lambda seconds: None)
    started: list[int] = []
    monkeypatch.setattr(runner, "spawn", lambda autofill: started.append(autofill.pk))
    return started


def test_autofill_with_a_token_is_refused_where_the_strategy_has_none(script, spawned):
    # the demo strategy sets up no autofill, as its page would say
    response = call(script, "post", "autofills/", script.secret, DEMO)
    assert response.status_code == 403
    assert response.json()["detail"] == "This test has no autofill."
    assert spawned == []


def test_autofill_and_its_limit_with_a_token(local_mode, spawned):
    token, secret = made(person("example-dev"))
    client = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
    response = call(client, "post", "autofills/", secret, TRIO)
    assert response.status_code == 201, response.content
    autofill = Autofill.objects.get()
    assert spawned == [autofill.pk] and autofill.requested_login == "example-dev"
    event = AuditEvent.objects.get(action="autofill")
    assert event.via_token == token and event.inputs == {"autofill": autofill.pk}
    for _ in range(runner.DAILY_LIMIT - 1):
        Autofill.objects.update(status=FAILED)
        assert call(client, "post", "autofills/", secret, TRIO).status_code == 201
    Autofill.objects.update(status=FAILED)
    response = call(client, "post", "autofills/", secret, TRIO)
    assert response.status_code == 429 and response.json()["code"] == "limit"


def test_refresh_with_a_token(script):
    response = call(script, "post", "pulls/refresh/", script.secret, {"project": "demo"})
    assert response.status_code == 200 and "jwoglom/TandemKit" in response.json()["repos"]
