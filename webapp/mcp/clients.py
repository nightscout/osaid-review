"""Who an MCP client is: registered with us (Dynamic Client Registration, RFC 7591, kept for
clients that know no better) or named by the https address of its own metadata document (Client
ID Metadata Documents, which the MCP spec prefers). Public clients only: no client secrets.

Redirect URIs are https, or http to a local address for a client on the person's own computer
(`localhost`, 127.0.0.1, [::1]), with no fragment and no user information. An authorization
request must name one of them exactly; for a local one the port may differ (OAuth 2.1 8.4.2:
native clients pick a free port each time).

Registration is open to anyone, as the spec has it, so it is bounded: REGISTRATIONS_PER_HOUR in
all, and PER_ADDRESS_PER_HOUR from one address (that count is kept in the cache, not the
database). A metadata document is fetched only when a signed-in person opens the consent page for
it: https only, from a public address only (no local, private, link-local or reserved
address, checked before connecting), no redirects, five seconds, 32 kB, and kept a day.
"""

import ipaddress
import json
import secrets
import socket
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from django.core.cache import cache
from django.utils import timezone

from tokens.models import OAuthClient
from tokens.oauth import Invalid

REGISTRATIONS_PER_HOUR = 60
PER_ADDRESS_PER_HOUR = 10
MAX_REDIRECTS = 5
NAME_MAX = 100
DOCUMENT_BYTES = 32 * 1024
DOCUMENT_SECONDS = 5
DOCUMENT_KEPT = timedelta(days=1)
CLIENT_PREFIX = "osrc_"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})


# ---------------------------------------------------------------- redirect URIs


def _parts(uri: str):
    if not isinstance(uri, str) or len(uri) > 500:
        return None
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018  (raises for a port that is not a number)
    except ValueError:
        return None
    if parts.fragment or "@" in parts.netloc or not parts.hostname:
        return None
    return parts


def is_local(uri: str) -> bool:
    parts = _parts(uri)
    return bool(parts) and parts.scheme == "http" and parts.hostname in LOCAL_HOSTS


def allowed_redirect(uri: str) -> bool:
    """https anywhere, or http to a local address."""
    parts = _parts(uri)
    if parts is None:
        return False
    return parts.scheme == "https" or is_local(uri)


def matches(registered: list[str], uri: str) -> bool:
    """Whether `uri` is one of the client's redirect URIs: exactly, or for a local one, all but
    the port."""
    if uri in registered:
        return True
    if not is_local(uri):
        return False
    asked = urlsplit(uri)
    for known in registered:
        if not is_local(known):
            continue
        have = urlsplit(known)
        if (have.hostname, have.path, have.query) == (asked.hostname, asked.path, asked.query):
            return True
    return False


def _checked_redirects(uris) -> list[str]:
    if not isinstance(uris, list) or not 1 <= len(uris) <= MAX_REDIRECTS:
        raise Invalid("invalid_redirect_uri", f"Give 1 to {MAX_REDIRECTS} redirect_uris.")
    for uri in uris:
        if not allowed_redirect(uri):
            raise Invalid(
                "invalid_redirect_uri",
                "Each redirect URI must be https, or http to localhost, with no fragment.",
            )
    return list(uris)


def _name(value) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not name or len(name) > NAME_MAX:
        raise Invalid("invalid_client_metadata", f"A client_name of 1 to {NAME_MAX} characters.")
    return name


# ---------------------------------------------------------------- Dynamic Client Registration


def register(metadata: dict, address: str) -> OAuthClient:
    """RFC 7591, for public clients that use the authorization code grant with PKCE."""
    if not isinstance(metadata, dict):
        raise Invalid("invalid_client_metadata", "The body must be a JSON object.")
    method = metadata.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise Invalid(
            "invalid_client_metadata",
            "Only public clients (token_endpoint_auth_method none) can register.",
        )
    grants = metadata.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or not set(grants) <= {"authorization_code", "refresh_token"}:
        raise Invalid("invalid_client_metadata", "grant_types: authorization_code, refresh_token.")
    responses = metadata.get("response_types", ["code"])
    if responses != ["code"]:
        raise Invalid("invalid_client_metadata", "response_types: code.")
    redirects = _checked_redirects(metadata.get("redirect_uris"))
    name = _name(metadata.get("client_name", ""))
    _bound(address)
    return OAuthClient.objects.create(
        client_id=CLIENT_PREFIX + secrets.token_urlsafe(18), name=name, redirect_uris=redirects
    )


def _bound(address: str) -> None:
    since = timezone.now() - timedelta(hours=1)
    recent = OAuthClient.objects.filter(metadata_document=False, created_at__gt=since).count()
    if recent >= REGISTRATIONS_PER_HOUR:
        raise Invalid("temporarily_unavailable", "Too many registrations. Try again later.")
    key = f"mcp-register:{address}"
    count = cache.get(key, 0)
    if count >= PER_ADDRESS_PER_HOUR:
        raise Invalid("temporarily_unavailable", "Too many registrations. Try again later.")
    cache.set(key, count + 1, 3600)


# ---------------------------------------------------------------- Client ID Metadata Documents


def is_document_id(client_id: str) -> bool:
    parts = _parts(client_id)
    return bool(parts) and parts.scheme == "https" and parts.path not in ("", "/")


def _public_host(host: str, port: int) -> None:
    """Every address the host resolves to is a public one."""
    try:
        found = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError:
        raise Invalid("invalid_client", "The client's metadata address does not resolve.") from None
    for *_, address in found:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast:
            raise Invalid("invalid_client", "The client's metadata address is not a public one.")


def fetch_document(client_id: str) -> dict:
    parts = urlsplit(client_id)
    _public_host(parts.hostname, parts.port or 443)
    try:
        response = requests.get(
            client_id,
            timeout=DOCUMENT_SECONDS,
            allow_redirects=False,
            stream=True,
            headers={"Accept": "application/json", "User-Agent": "osaid-review"},
        )
    except requests.RequestException:
        raise Invalid("invalid_client", "The client's metadata could not be fetched.") from None
    try:
        if response.status_code != 200:
            raise Invalid("invalid_client", "The client's metadata could not be fetched.")
        body = response.raw.read(DOCUMENT_BYTES + 1, decode_content=True)
    finally:
        response.close()
    if len(body) > DOCUMENT_BYTES:
        raise Invalid("invalid_client", "The client's metadata is too large.")
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise Invalid("invalid_client", "The client's metadata is not JSON.") from None
    if not isinstance(document, dict) or document.get("client_id") != client_id:
        raise Invalid("invalid_client", "The client's metadata names another client_id.")
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise Invalid("invalid_client", "Only public clients are supported.")
    return document


def from_document(client_id: str) -> OAuthClient:
    """The client a metadata document describes, fetched now unless it was within a day."""
    known = OAuthClient.objects.filter(client_id=client_id, metadata_document=True).first()
    if known is not None and known.fetched_at and timezone.now() - known.fetched_at < DOCUMENT_KEPT:
        return known
    document = fetch_document(client_id)
    values = {
        "name": _name(document.get("client_name", "")),
        "redirect_uris": _checked_redirects(document.get("redirect_uris")),
        "metadata_document": True,
        "fetched_at": timezone.now(),
    }
    client, _ = OAuthClient.objects.update_or_create(client_id=client_id, defaults=values)
    return client


# ---------------------------------------------------------------- either


def known(client_id: str) -> OAuthClient:
    """The client for the token and revocation endpoints: one registered here, or one whose
    metadata document the authorize endpoint has fetched."""
    client = OAuthClient.objects.filter(client_id=client_id or "").first()
    if client is None:
        raise Invalid("invalid_client", "Unknown client_id.")
    return client


def for_authorize(client_id: str) -> OAuthClient:
    if is_document_id(client_id):
        return from_document(client_id)
    return known(client_id)
