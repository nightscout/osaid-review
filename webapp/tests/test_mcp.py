"""The MCP server and its authorization server: the metadata documents, the 401 challenge, client
registration (dynamic, and metadata documents), the authorize endpoint with its consent page,
the token endpoint (codes, PKCE, refresh rotation, audience), and every tool, each through the
API's own code with its refusals. The invented GitHub and the stand-in drivers only."""

import base64
import json
import logging
import secrets
import socket
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import responses
from django.test import Client
from django.utils import timezone

from autofill import backends, runner
from drivers.base import Status
from github.fixtures import Identity
from mcp import clients, tools
from runs.models import AuditEvent, TestRun
from tests.autofill_helpers import person
from tests.follow_helpers import make_run, scripted
from tests.runs_helpers import DEPLOYED
from tests.test_api_writes import TANDEM, dispatched  # noqa: F401  (a fixture)
from tests.test_runs_live_checks import NOT_IN_TEAM, Changing
from tokens import issue, oauth
from tokens.models import MCP_ACCESS, MCP_REFRESH, READ, WRITE, ApiToken, OAuthClient

TEAM = "nightscout/trio-codeowners"
ORIGIN = "http://testserver"
RESOURCE = ORIGIN + "/mcp"
REDIRECT = "http://127.0.0.1:33418/callback"
DEMO = {**TANDEM, "project": "demo", "strategy": "s"}


# ---------------------------------------------------------------- the person and their app


@pytest.fixture
def gw(use_gateway):
    from tests.conftest import SHIPPED_FIXTURES, SHIPPED_PULL_FIXTURES

    return use_gateway(
        Changing.from_path(
            SHIPPED_FIXTURES, {"someone": Identity(teams={TEAM})}, pulls_path=SHIPPED_PULL_FIXTURES
        )
    )


@pytest.fixture
def browser(gw, use_registry, django_user_model):
    """Someone in the demo project's team, signed in with GitHub in a browser."""
    use_registry(DEPLOYED)
    browser = Client()
    browser.force_login(django_user_model.objects.create(username="someone"))
    return browser


def register(client, **metadata):
    body = {"client_name": "Example Agent", "redirect_uris": [REDIRECT], **metadata}
    return client.post("/oauth/register", json.dumps(body), content_type="application/json")


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    return verifier, oauth.s256(verifier)


def authorize_query(client_id: str, challenge: str, /, **more) -> dict:
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-123",
        "scope": "osaid:read osaid:write",
        "resource": RESOURCE,
        **more,
    }


def returned(response) -> dict:
    """The query a redirect to the client carries."""
    assert response.status_code == 302, response.content
    location = response["Location"]
    assert location.startswith("http://127.0.0.1:")
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def code_for(browser, client_id: str, *, write=True, **more) -> tuple[str, str]:
    verifier, challenge = pkce()
    query = authorize_query(client_id, challenge, **more)
    assert browser.get("/oauth/authorize", query).status_code == 200  # the consent page
    form = {**query, "decision": "allow", **({"write": "1"} if write else {})}
    back = returned(browser.post("/oauth/authorize", form))
    assert back["state"] == "st-123" and back["iss"] == ORIGIN
    return back["code"], verifier


def exchange(client, client_id, code, verifier, **more):
    return client.post(
        "/oauth/token",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": RESOURCE,
            **more,
        },
    )


@pytest.fixture
def connected(browser):
    """An MCP client the person connected with read and write: its client_id and tokens."""
    client_id = register(Client()).json()["client_id"]
    code, verifier = code_for(browser, client_id)
    answer = exchange(Client(), client_id, code, verifier).json()
    return {"client_id": client_id, **answer}


class Mcp:
    """An MCP client's HTTP: legacy (no _meta) unless `modern`."""

    def __init__(self, token: str, modern: bool = False):
        self.http = Client()
        self.token = token
        self.modern = modern
        self.next_id = 0

    def send(self, method: str, params: dict | None = None, *, headers=None, **body):
        self.next_id += 1
        params = dict(params or {})
        extra = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}
        if self.modern:
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
            extra |= {"HTTP_MCP_PROTOCOL_VERSION": "2026-07-28", "HTTP_MCP_METHOD": method}
            if method == "tools/call":
                extra["HTTP_MCP_NAME"] = params["name"]
        extra |= headers or {}
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params, **body}
        return self.http.post("/mcp", json.dumps(message), content_type="application/json", **extra)

    def call(self, name: str, **arguments) -> dict:
        response = self.send("tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.content
        return response.json()["result"]


def data(result: dict) -> dict:
    return result["structuredContent"]


# ---------------------------------------------------------------- metadata and the challenge


def test_the_resource_metadata_names_the_endpoint_and_its_authorization_server(client, db):
    for path in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    ):
        response = client.get(path)
        assert response.status_code == 200 and response["Access-Control-Allow-Origin"] == "*"
        assert response.json() == {
            "resource": RESOURCE,
            "authorization_servers": [ORIGIN],
            "scopes_supported": ["osaid:read", "osaid:write"],
            "bearer_methods_supported": ["header"],
            "resource_name": "osaid-review",
        }


def test_the_authorization_server_metadata(client, db):
    found = client.get("/.well-known/oauth-authorization-server").json()
    assert found["issuer"] == ORIGIN
    assert found["authorization_endpoint"] == ORIGIN + "/oauth/authorize"
    assert found["token_endpoint"] == ORIGIN + "/oauth/token"
    assert found["registration_endpoint"] == ORIGIN + "/oauth/register"
    assert found["code_challenge_methods_supported"] == ["S256"]
    assert found["token_endpoint_auth_methods_supported"] == ["none"]
    assert found["authorization_response_iss_parameter_supported"] is True
    assert found["client_id_metadata_document_supported"] is True


def test_no_token_is_a_401_naming_the_metadata_and_a_session_does_not_count(browser):
    for http in (Client(), browser):
        response = http.post("/mcp", "{}", content_type="application/json")
        assert response.status_code == 401
        challenge = response["WWW-Authenticate"]
        assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"' in challenge
        assert 'scope="osaid:read osaid:write"' in challenge


def test_only_an_mcp_access_token_for_this_endpoint_is_taken(connected, browser):
    _, secret = issue.make(person("someone"), "script", 90, WRITE)
    for token in (secret, connected["refresh_token"], "osm_nope", "gho_github_token"):
        response = Mcp(token).send("ping")
        assert response.status_code == 401, token
        assert 'error="invalid_token"' in response["WWW-Authenticate"]
    ApiToken.objects.filter(kind=MCP_ACCESS).update(resource="https://elsewhere.example/mcp")
    assert Mcp(connected["access_token"]).send("ping").status_code == 401  # another audience


def test_an_access_token_is_not_an_api_token(connected):
    http = Client()
    response = http.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {connected['access_token']}")
    assert response.status_code == 401


def test_an_expired_or_revoked_access_token_is_a_401(connected):
    mcp = Mcp(connected["access_token"])
    assert mcp.send("ping").status_code == 200
    ApiToken.objects.filter(kind=MCP_ACCESS).update(expires_at=timezone.now())
    assert mcp.send("ping").status_code == 401


# ---------------------------------------------------------------- registration


def test_registration_gives_a_public_client_its_id(db):
    response = register(Client())
    assert response.status_code == 201
    body = response.json()
    assert body["client_id"].startswith("osrc_") and body["redirect_uris"] == [REDIRECT]
    assert body["token_endpoint_auth_method"] == "none"
    assert response["Access-Control-Allow-Origin"] == "*"


@pytest.mark.parametrize(
    "metadata",
    [
        {"redirect_uris": ["http://example.org/callback"]},  # http, not this computer
        {"redirect_uris": ["myapp://callback"]},
        {"redirect_uris": ["https://example.org/cb#x"]},
        {"redirect_uris": ["https://user@example.org/cb"]},
        {"redirect_uris": []},
        {"redirect_uris": ["https://example.org/cb"] * 6},
        {"client_name": ""},
        {"client_name": "x" * 101},
        {"token_endpoint_auth_method": "client_secret_basic"},
        {"grant_types": ["client_credentials"]},
        {"response_types": ["token"]},
    ],
)
def test_registration_takes_only_what_is_safe(db, metadata):
    response = register(Client(), **metadata)
    assert response.status_code == 400 and "error" in response.json()
    assert not OAuthClient.objects.exists()


def test_registration_is_bounded(db, monkeypatch):
    monkeypatch.setattr(clients, "REGISTRATIONS_PER_HOUR", 2)
    assert register(Client()).status_code == 201
    assert register(Client(), redirect_uris=["https://example.org/cb"]).status_code == 201
    response = register(Client())
    assert response.status_code == 429 and response.json()["error"] == "temporarily_unavailable"


def test_registration_is_bounded_per_address(db, monkeypatch):
    from django.core.cache import cache

    cache.clear()
    monkeypatch.setattr(clients, "PER_ADDRESS_PER_HOUR", 1)
    assert register(Client()).status_code == 201
    assert register(Client()).status_code == 429


# ---------------------------------------------------------------- authorize


@pytest.fixture
def registered(db):
    return register(Client()).json()["client_id"]


def test_authorize_needs_github_sign_in_first(registered, gw, use_registry):
    use_registry(DEPLOYED)
    _, challenge = pkce()
    response = Client().get("/oauth/authorize", authorize_query(registered, challenge))
    assert response.status_code == 302 and response["Location"].startswith("/accounts/login/")


def test_authorize_refuses_on_its_own_page_what_must_not_be_redirected_to(browser, registered):
    _, challenge = pkce()
    for wrong in (
        {"client_id": "osrc_unknown"},
        {"redirect_uri": "http://127.0.0.1:33418/elsewhere"},
        {"redirect_uri": "https://attacker.example/callback"},
    ):
        response = browser.get("/oauth/authorize", authorize_query(registered, challenge, **wrong))
        assert response.status_code == 400, wrong
        assert "This app cannot connect" in response.content.decode()


@pytest.mark.parametrize(
    ("wrong", "error"),
    [
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"resource": "https://elsewhere.example/mcp"}, "invalid_target"),
        ({"scope": "admin"}, "invalid_scope"),
    ],
)
def test_authorize_sends_other_errors_back_with_state_and_issuer(browser, registered, wrong, error):
    _, challenge = pkce()
    back = returned(
        browser.get("/oauth/authorize", authorize_query(registered, challenge, **wrong))
    )
    assert back["error"] == error and back["state"] == "st-123" and back["iss"] == ORIGIN
    assert "code" not in back


def test_the_consent_page_names_the_client_where_it_goes_and_what_it_may_do(browser, registered):
    _, challenge = pkce()
    html = browser.get("/oauth/authorize", authorize_query(registered, challenge)).content.decode()
    assert "Connect Example Agent?" in html and "127.0.0.1" in html
    assert "It sends you back to this computer" in html
    assert 'name="write" value="1" checked' in html
    read_only = authorize_query(registered, challenge, scope="osaid:read")
    assert 'name="write"' not in browser.get("/oauth/authorize", read_only).content.decode()


def _form_action(response) -> list[str]:
    policy = response["Content-Security-Policy"]
    directive = next(d for d in policy.split("; ") if d.startswith("form-action "))
    return directive.split()[1:]


def test_the_consent_page_lets_its_form_redirect_to_this_apps_own_address(browser, registered):
    # Browsers hold a form's redirects to form-action: without the app's own origin there, the
    # Authorize button's 302 is blocked and the window just stays open.
    _, challenge = pkce()
    page = browser.get("/oauth/authorize", authorize_query(registered, challenge))
    assert _form_action(page) == ["'self'", "https://github.com", "http://127.0.0.1:33418"]
    # a local app picks a new port each time: the page allows the one this request names
    other = authorize_query(registered, challenge, redirect_uri="http://127.0.0.1:50123/callback")
    assert _form_action(browser.get("/oauth/authorize", other))[-1] == "http://127.0.0.1:50123"
    # every other page keeps the usual targets only
    assert _form_action(browser.get("/tokens/")) == ["'self'", "https://github.com"]


@pytest.mark.parametrize(
    ("uri", "target"),
    [
        ("https://app.example.org/oauth/callback", "https://app.example.org"),
        ("https://app.example.org:8443/cb?x=1", "https://app.example.org:8443"),
        ("http://localhost:6274/oauth/callback", "http://localhost:6274"),
        ("http://[::1]:6274/callback", "http:"),  # CSP cannot name an IPv6 address
    ],
)
def test_a_redirect_uris_form_target_is_its_origin(uri, target):
    from mcp.auth import form_target

    assert form_target(uri) == target


def test_the_consent_post_needs_csrf_and_denying_sends_access_denied(browser, registered):
    _, challenge = pkce()
    query = authorize_query(registered, challenge)
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(person("someone"))
    assert strict.post("/oauth/authorize", {**query, "decision": "allow"}).status_code == 403
    back = returned(browser.post("/oauth/authorize", {**query, "decision": "deny"}))
    assert back["error"] == "access_denied" and "code" not in back


def test_a_local_redirect_may_come_back_on_another_port(browser, registered):
    other = "http://127.0.0.1:50001/callback"
    _, challenge = pkce()
    query = authorize_query(registered, challenge, redirect_uri=other)
    response = browser.post("/oauth/authorize", {**query, "decision": "allow", "write": "1"})
    assert response.status_code == 302 and response["Location"].startswith(other + "?")


def test_unticking_write_gives_a_read_only_connection(browser, registered):
    code, verifier = code_for(browser, registered, write=False)
    answer = exchange(Client(), registered, code, verifier).json()
    assert answer["scope"] == "osaid:read"
    assert ApiToken.objects.get(kind=MCP_ACCESS).scope == READ
    event = AuditEvent.objects.get(action="mcp_connected")
    assert event.login == "someone" and event.inputs["scope"] == READ


# ---------------------------------------------------------------- the token endpoint


def test_a_code_becomes_a_short_lived_access_token_and_a_refresh_token(browser, registered):
    code, verifier = code_for(browser, registered)
    response = exchange(Client(), registered, code, verifier)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    answer = response.json()
    assert answer["access_token"].startswith("osm_") and answer["refresh_token"].startswith("osmr_")
    assert answer["token_type"] == "Bearer" and answer["expires_in"] == 3600
    assert answer["scope"] == "osaid:read osaid:write"
    access = ApiToken.objects.get(kind=MCP_ACCESS)
    assert access.resource == RESOURCE and access.scope == WRITE
    assert access.expires_at - timezone.now() <= timedelta(hours=1)
    assert access.digest == issue.digest(answer["access_token"])  # only the hash is kept
    assert not ApiToken.objects.filter(prefix=answer["access_token"]).exists()


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"code_verifier": "x" * 50}, "invalid_grant"),
        ({"redirect_uri": "http://127.0.0.1:1/other"}, "invalid_grant"),
        ({"resource": "https://elsewhere.example/mcp"}, "invalid_target"),
        ({"grant_type": "password"}, "unsupported_grant_type"),
    ],
)
def test_the_code_exchange_checks_everything(browser, registered, change, error):
    code, verifier = code_for(browser, registered)
    response = exchange(Client(), registered, code, verifier, **change)
    assert response.status_code == 400 and response.json()["error"] == error
    assert not ApiToken.objects.filter(kind=MCP_ACCESS).exists()


def test_a_code_is_for_its_own_client_and_an_unknown_client_is_a_401(browser, registered):
    other = register(Client(), client_name="Other").json()["client_id"]
    code, verifier = code_for(browser, registered)
    assert exchange(Client(), other, code, verifier).json()["error"] == "invalid_grant"
    response = exchange(Client(), "osrc_nobody", code, verifier)
    assert response.status_code == 401 and response.json()["error"] == "invalid_client"


def test_a_code_used_twice_revokes_what_it_gave(browser, registered):
    code, verifier = code_for(browser, registered)
    first = exchange(Client(), registered, code, verifier).json()
    again = exchange(Client(), registered, code, verifier)
    assert again.json()["error"] == "invalid_grant"
    assert Mcp(first["access_token"]).send("ping").status_code == 401


def test_a_code_expires_in_minutes(browser, registered):
    from tokens.models import AuthorizationCode

    code, verifier = code_for(browser, registered)
    AuthorizationCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert exchange(Client(), registered, code, verifier).json()["error"] == "invalid_grant"


def refresh(client_id, token, **more):
    return Client().post(
        "/oauth/token",
        {"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id, **more},
    )


def test_a_refresh_rotates_and_a_rotated_token_used_again_ends_the_connection(connected):
    client_id = connected["client_id"]
    second = refresh(client_id, connected["refresh_token"]).json()
    assert second["refresh_token"] != connected["refresh_token"]
    assert Mcp(connected["access_token"]).send("ping").status_code == 401  # replaced
    assert Mcp(second["access_token"]).send("ping").status_code == 200
    stolen = refresh(client_id, connected["refresh_token"])
    assert stolen.json()["error"] == "invalid_grant"
    assert Mcp(second["access_token"]).send("ping").status_code == 401  # the whole grant
    assert refresh(client_id, second["refresh_token"]).json()["error"] == "invalid_grant"


def test_a_refresh_may_narrow_the_scope_never_widen_it(browser, registered):
    code, verifier = code_for(browser, registered, write=False)
    answer = exchange(Client(), registered, code, verifier).json()
    widened = refresh(registered, answer["refresh_token"], scope="osaid:read osaid:write")
    assert widened.json()["error"] == "invalid_scope"


def test_a_refresh_token_belongs_to_its_client(connected):
    other = register(Client(), client_name="Other").json()["client_id"]
    assert refresh(other, connected["refresh_token"]).json()["error"] == "invalid_grant"


def test_revocation_ends_the_connection(connected):
    response = Client().post(
        "/oauth/revoke", {"token": connected["refresh_token"], "client_id": connected["client_id"]}
    )
    assert response.status_code == 200
    assert Mcp(connected["access_token"]).send("ping").status_code == 401


# ---------------------------------------------------------------- client metadata documents


DOCUMENT_URL = "https://agent.example/oauth/client.json"


@pytest.fixture
def public_dns(monkeypatch):
    answers = {"agent.example": "93.184.216.34"}

    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answers[host], port))]

    monkeypatch.setattr(clients.socket, "getaddrinfo", resolve)
    return answers


def document(**more) -> dict:
    return {"client_id": DOCUMENT_URL, "client_name": "Agent", "redirect_uris": [REDIRECT], **more}


@responses.activate
def test_a_metadata_document_client_is_fetched_kept_a_day_and_connects(browser, public_dns):
    responses.get(DOCUMENT_URL, json=document())
    code, verifier = code_for(browser, DOCUMENT_URL)
    answer = exchange(Client(), DOCUMENT_URL, code, verifier).json()
    assert answer["access_token"].startswith("osm_")
    assert OAuthClient.objects.get(client_id=DOCUMENT_URL).metadata_document is True
    code_for(browser, DOCUMENT_URL)
    assert len(responses.calls) == 1  # kept


@responses.activate
@pytest.mark.parametrize(
    "served",
    [
        {"json": document(client_id="https://agent.example/other.json")},
        {"json": document(redirect_uris=["http://example.org/cb"])},
        {"json": document(token_endpoint_auth_method="private_key_jwt")},
        {"body": "not json"},
        {"body": "x" * (40 * 1024)},
        {"status": 302, "headers": {"Location": "http://169.254.169.254/"}},
        {"status": 404},
    ],
)
def test_a_metadata_document_that_is_not_right_is_refused(browser, public_dns, served):
    responses.get(DOCUMENT_URL, **served)
    _, challenge = pkce()
    response = browser.get("/oauth/authorize", authorize_query(DOCUMENT_URL, challenge))
    assert response.status_code == 400
    assert not OAuthClient.objects.exists()


@responses.activate
@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"])
def test_a_metadata_document_on_a_private_address_is_never_fetched(browser, public_dns, address):
    public_dns["agent.example"] = address
    _, challenge = pkce()
    response = browser.get("/oauth/authorize", authorize_query(DOCUMENT_URL, challenge))
    assert response.status_code == 400 and len(responses.calls) == 0


# ---------------------------------------------------------------- the protocol


def test_legacy_initialize_and_no_session(connected):
    mcp = Mcp(connected["access_token"])
    response = mcp.send(
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}},
    )
    result = response.json()["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "osaid-review" and "tools" in result["capabilities"]
    assert "Mcp-Session-Id" not in response
    unknown = mcp.send("initialize", {"protocolVersion": "2099-01-01"}).json()["result"]
    assert unknown["protocolVersion"] == "2025-11-25"
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    sent = mcp.http.post(
        "/mcp",
        json.dumps(note),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {mcp.token}",
    )
    assert sent.status_code == 202


def test_get_delete_batches_and_other_origins_are_refused(connected):
    mcp = Mcp(connected["access_token"])
    auth = {"HTTP_AUTHORIZATION": f"Bearer {mcp.token}"}
    assert mcp.http.get("/mcp", **auth).status_code == 405
    assert mcp.http.delete("/mcp", **auth).status_code == 405
    batch = mcp.http.post("/mcp", "[]", content_type="application/json", **auth)
    assert batch.status_code == 400
    assert mcp.send("ping", headers={"HTTP_ORIGIN": "https://evil.example"}).status_code == 403
    assert mcp.send("ping", headers={"HTTP_ORIGIN": ORIGIN}).status_code == 200


def test_modern_requests_carry_their_version_and_headers(connected):
    mcp = Mcp(connected["access_token"], modern=True)
    listed = mcp.send("tools/list").json()["result"]
    assert listed["resultType"] == "complete"
    discover = mcp.send("server/discover").json()["result"]
    assert "2026-07-28" in discover["supportedVersions"]
    assert "2025-06-18" in discover["supportedVersions"]
    mismatch = mcp.send("tools/list", headers={"HTTP_MCP_METHOD": "ping"})
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == -32020
    wrong_version = mcp.send("tools/list", headers={"HTTP_MCP_PROTOCOL_VERSION": "2025-11-25"})
    assert wrong_version.json()["error"]["code"] == -32020
    name = mcp.send(
        "tools/call", {"name": "whoami", "arguments": {}}, headers={"HTTP_MCP_NAME": "list_runs"}
    )
    assert name.status_code == 400 and name.json()["error"]["code"] == -32020
    encoded = "=?base64?" + base64.b64encode(b"whoami").decode() + "?="
    ok = mcp.send(
        "tools/call", {"name": "whoami", "arguments": {}}, headers={"HTTP_MCP_NAME": encoded}
    )
    assert ok.json()["result"]["structuredContent"]["login"] == "someone"
    missing = mcp.send("resources/list")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == -32601


def test_a_version_the_server_does_not_speak_is_named_with_those_it_does(connected):
    mcp = Mcp(connected["access_token"], modern=True)
    response = mcp.http.post(
        "/mcp",
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2099-01-01"}},
            }
        ),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {mcp.token}",
        HTTP_MCP_PROTOCOL_VERSION="2099-01-01",
        HTTP_MCP_METHOD="tools/list",
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == -32022 and error["data"]["requested"] == "2099-01-01"
    assert "2026-07-28" in error["data"]["supported"]


def test_the_tools_cover_the_api_and_say_which_only_read(connected):
    listed = Mcp(connected["access_token"]).send("tools/list").json()["result"]["tools"]
    by_name = {tool["name"]: tool for tool in listed}
    assert set(by_name) == set(tools.BY_NAME)
    for name in (
        "list_pull_requests",
        "get_pull_request",
        "list_runs",
        "get_run",
        "list_autofills",
        "get_autofill",
        "list_projects",
        "get_project",
        "whoami",
        "preview_test_run",
    ):
        assert by_name[name]["annotations"]["readOnlyHint"] is True, name
    for name in (
        "start_test_run",
        "cancel_test_run",
        "start_autofill",
        "refresh_pull_requests",
        "change_assignees",
    ):
        assert by_name[name]["annotations"]["readOnlyHint"] is False, name
    for name in ("cancel_test_run", "change_assignees"):
        assert by_name[name]["annotations"]["destructiveHint"] is True, name
    assert by_name["start_test_run"]["inputSchema"]["required"][-1] == "confirm_token"


# ---------------------------------------------------------------- the tools


def test_reads_go_through_the_apis_own_queries(connected):
    mcp = Mcp(connected["access_token"])
    assert data(mcp.call("whoami"))["projects"]["demo"]["may_start"] is True
    projects = data(mcp.call("list_projects"))["projects"]
    assert [p["key"] for p in projects] == ["demo"]
    assert data(mcp.call("get_project", key="demo"))["strategies"][0]["key"] == "s"
    run = make_run(person("someone"), project_key="demo", strategy_key="s")
    runs = data(mcp.call("list_runs", who="mine"))
    assert runs["count"] == 1 and runs["results"][0]["id"] == run.pk
    one = data(mcp.call("get_run", id=run.pk))
    assert one["id"] == run.pk and "driver_state" not in one
    missing = mcp.call("get_pull_request", id=999999)
    assert missing["isError"] is True and data(missing)["code"] == "not_found"
    bad = mcp.call("list_runs", state="nope")
    assert bad["isError"] is True and data(bad)["code"] == "invalid"
    assert data(mcp.call("list_autofills"))["count"] == 0
    assert mcp.call("get_run")["isError"] is True  # id is required


def test_run_reads_ask_the_driver_about_a_stale_run(connected):
    mcp = Mcp(connected["access_token"])
    with scripted() as (driver, _):
        driver.status = Status(state="completed", conclusion="success")
        run = make_run(person("someone"), project_key="demo", strategy_key="s")
        one = data(mcp.call("get_run", id=run.pk))
        assert one["state"] == "completed" and one["checked_at"] is not None
        assert driver.count("sync") == 1
        other = make_run(person("someone"), project_key="demo", strategy_key="s")
        rows = {row["id"]: row for row in data(mcp.call("list_runs"))["results"]}
        assert rows[other.pk]["state"] == "completed"
        assert driver.count("sync") == 2  # the first, just checked and ended, is not asked again


def test_starting_a_test_takes_the_confirm_step(connected, dispatched):  # noqa: F811
    mcp = Mcp(connected["access_token"])
    preview = mcp.call("preview_test_run", **DEMO, values={"note": "look"})
    found = data(preview)
    assert preview["isError"] is False and found["starts"] is True and found["confirm_token"]
    assert not TestRun.objects.exists() and dispatched == []
    # without the token, with another's, or for other arguments: nothing starts
    for wrong in ({}, {"confirm_token": "x"}):
        refused = mcp.call("start_test_run", **DEMO, values={"note": "look"}, **wrong)
        assert refused["isError"] is True and data(refused)["code"] == "confirm_required"
    other = mcp.call(
        "start_test_run", **DEMO, values={"note": "else"}, confirm_token=found["confirm_token"]
    )
    assert data(other)["code"] == "confirm_required"
    assert not TestRun.objects.exists() and dispatched == []
    started = mcp.call(
        "start_test_run", **DEMO, values={"note": "look"}, confirm_token=found["confirm_token"]
    )
    run = TestRun.objects.get()
    assert started["isError"] is False and data(started)["id"] == run.pk
    assert run.via_token.kind == MCP_ACCESS and run.requested_login == "someone"
    assert len(dispatched) == 1
    # the same again is the page's duplicate
    again = mcp.call(
        "start_test_run", **DEMO, values={"note": "look"}, confirm_token=found["confirm_token"]
    )
    assert data(again)["code"] == "duplicate"


def test_a_confirm_token_is_bound_to_the_connection(browser, connected):
    first = Mcp(connected["access_token"])
    token = data(first.call("preview_test_run", **DEMO))["confirm_token"]
    other_client = register(Client(), client_name="Other").json()["client_id"]
    code, verifier = code_for(browser, other_client)
    second = Mcp(exchange(Client(), other_client, code, verifier).json()["access_token"])
    refused = second.call("start_test_run", **DEMO, confirm_token=token)
    assert data(refused)["code"] == "confirm_required"


def test_a_start_rechecks_access_with_github_now(connected, gw, dispatched):  # noqa: F811
    mcp = Mcp(connected["access_token"])
    token = data(mcp.call("preview_test_run", **DEMO))["confirm_token"]
    gw.identities["someone"].teams.clear()
    refused = mcp.call("start_test_run", **DEMO, confirm_token=token)
    assert refused["isError"] is True and data(refused)["detail"].startswith(NOT_IN_TEAM)
    assert not TestRun.objects.exists() and dispatched == []


def test_a_read_only_connection_gets_a_403_naming_the_scope_for_writes(browser, registered):
    code, verifier = code_for(browser, registered, write=False)
    mcp = Mcp(exchange(Client(), registered, code, verifier).json()["access_token"])
    assert data(mcp.call("whoami"))["login"] == "someone"
    response = mcp.send("tools/call", {"name": "preview_test_run", "arguments": DEMO})
    assert response.status_code == 403
    challenge = response["WWW-Authenticate"]
    assert 'error="insufficient_scope"' in challenge and "osaid:write" in challenge
    call = {"name": "change_assignees", "arguments": {"id": 1, "add": ["@me"]}}
    assert mcp.send("tools/call", call).status_code == 403


@pytest.fixture
def fake_pair():
    with scripted() as pair:
        yield pair


def test_cancel_is_the_run_pages_stop(connected, fake_pair):
    driver, _ = fake_pair
    mcp = Mcp(connected["access_token"])
    mine = make_run(person("someone"), state="in_progress", project_key="demo", strategy_key="s")
    theirs = make_run(person("other"), state="in_progress", project_key="demo", strategy_key="s")
    assert data(mcp.call("cancel_test_run", id=theirs.pk))["code"] == "forbidden"
    done = mcp.call("cancel_test_run", id=mine.pk)
    assert done["isError"] is False and driver.count("cancel") == 1
    assert AuditEvent.objects.get(action="cancel").via_token.kind == MCP_ACCESS


def test_autofill_and_refresh_are_the_pages_buttons(connected, settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path
    settings.AUTOFILL_BACKEND = "fake"
    monkeypatch.setattr(backends, "_pause", lambda seconds: None)
    monkeypatch.setattr(runner, "spawn", lambda autofill: None)
    mcp = Mcp(connected["access_token"])
    refused = mcp.call("start_autofill", **DEMO)
    assert data(refused)["detail"] == "This test has no autofill."
    refreshed = data(mcp.call("refresh_pull_requests", project="demo"))
    assert "jwoglom/TandemKit" in refreshed["repos"]


def test_someone_who_loses_all_access_is_refused_at_the_gate(connected, gw):
    gw.identities["someone"].teams.clear()
    from accounts import access

    access.refresh_everyone()  # as housekeeping reads it again
    response = Mcp(connected["access_token"]).send("ping")
    assert response.status_code == 403 and response.json()["code"] == "access_denied"


# ---------------------------------------------------------------- the page


def test_the_tokens_page_lists_connected_apps_and_disconnects_them(connected, browser):
    from tests.pulls_helpers import post

    html = browser.get("/tokens/").content.decode()
    assert "Connected apps" in html and "Example Agent" in html
    grant = ApiToken.objects.get(kind=MCP_REFRESH).grant
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(person("someone"))
    assert post(strict, f"/tokens/apps/{grant}/disconnect/").status_code == 302
    assert Mcp(connected["access_token"]).send("ping").status_code == 401
    assert AuditEvent.objects.filter(action="mcp_revoked").count() == 1
    assert "No apps are connected." in browser.get("/tokens/").content.decode()


def test_someone_else_cannot_disconnect_your_app(connected, django_user_model, gw):
    grant = ApiToken.objects.get(kind=MCP_REFRESH).grant
    gw.identities["intruder"] = Identity(teams={TEAM})
    intruder = Client()
    intruder.force_login(django_user_model.objects.create(username="intruder"))
    assert intruder.post(f"/tokens/apps/{grant}/disconnect/").status_code == 404
    assert Mcp(connected["access_token"]).send("ping").status_code == 200


def test_each_calls_timing_line_names_its_method_and_tool_never_what_the_client_made_up(
    connected, caplog
):
    from tests.test_timing import timing_lines

    mcp = Mcp(connected["access_token"])
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        mcp.send("ping")
        mcp.call("whoami")
        mcp.send("tools/call", {"name": "made-up\nrequest GET /fake 200", "arguments": {}})
        mcp.send("made/up")
    named = [line["mcp"] for line in timing_lines(caplog)]
    assert named == ["ping", "tools/call whoami", "tools/call unknown", "other"]
    assert "made-up" not in caplog.text and "made/up" not in caplog.text
