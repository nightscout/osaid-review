"""The media proxy: signed addresses only, GitHub's hosts only, headers that keep a file a file."""

import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core import signing

from github import GitHubUnavailable, NotFound
from github.gateway import MEDIA_TYPES, Media
from pulls.render.media import MAX_AGE_SECONDS, proxy_url
from tests.conftest import make_gateway

IMAGE = "https://github.com/user-attachments/assets/1f2e3d4c-aaaa-bbbb-cccc-0123456789ab"
BYTES = b"0123456789"


class MediaGateway:
    """The invented GitHub data, plus a fetch_media that serves ten bytes (or what it is told)."""

    def __init__(self, inner, *, content_type="image/png", error=None):
        self.inner = inner
        self.content_type = content_type
        self.error = error
        self.calls: list[tuple[str, str | None]] = []
        self.closed = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def fetch_media(self, url, byte_range=None):
        self.calls.append((url, byte_range))
        if self.error:
            raise self.error
        body, status, content_range = BYTES, 200, ""
        if byte_range == "bytes=2-5":
            body, status, content_range = BYTES[2:6], 206, "bytes 2-5/10"

        def close():
            self.closed += 1

        return Media(
            status=status,
            content_type=self.content_type,
            chunks=iter([body[:2], body[2:]]),
            length=len(body),
            content_range=content_range,
            close=close,
        )


@pytest.fixture
def me(client, gateway, django_user_model):
    client.force_login(django_user_model.objects.create(username="someone"))


@pytest.fixture
def media(use_gateway, me):
    return use_gateway(MediaGateway(make_gateway_for_someone()))


def make_gateway_for_someone():
    from github.fixtures import Identity

    return make_gateway(someone=Identity(teams={"nightscout/trio-codeowners"}))


def fetch(client, url=IMAGE, *, signature=None, method="get", **headers):
    address = proxy_url(url)
    if signature is not None:
        query = parse_qs(urlsplit(address).query)
        address = f"/media/?u={query['u'][0]}&s={signature}"
    return getattr(client, method)(address, **headers)


def body_of(response) -> bytes:
    return b"".join(response.streaming_content)


def test_the_address_is_a_signed_path_on_this_app():
    address = proxy_url(IMAGE)
    parts = urlsplit(address)
    query = parse_qs(parts.query)
    assert parts.path == "/media/"
    assert query["u"] == [IMAGE]
    assert query["s"][0]


def test_a_signed_address_serves_the_file(client, media):
    response = fetch(client)
    assert response.status_code == 200
    assert body_of(response) == BYTES
    assert response["Content-Type"] == "image/png"
    assert response["Content-Length"] == "10"
    assert response["Accept-Ranges"] == "bytes"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert response["Content-Disposition"] == "inline"
    assert response["Cache-Control"] == "private, max-age=600"
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
    assert media.calls == [(IMAGE, None)]
    assert media.closed == 1


@pytest.mark.parametrize("signature", [None, "", "x", "1abcde:tampered"])
def test_a_missing_or_wrong_signature_is_refused(client, media, signature):
    address = f"/media/?u={IMAGE}" if signature is None else f"/media/?u={IMAGE}&s={signature}"
    assert client.get(address).status_code == 404
    assert client.get("/media/").status_code == 404
    assert media.calls == []


def test_a_signature_for_another_address_is_refused(client, media):
    other = proxy_url(IMAGE.replace("1f2e3d4c", "ffffffff"))
    signature = parse_qs(urlsplit(other).query)["s"][0]
    assert fetch(client, signature=signature).status_code == 404
    assert media.calls == []


def test_a_signature_made_with_another_salt_is_refused(client, media):
    forged = signing.TimestampSigner(salt="something-else").sign(IMAGE)[len(IMAGE) + 1 :]
    assert fetch(client, signature=forged).status_code == 404


def test_an_old_signature_is_refused(client, media, monkeypatch):
    address = proxy_url(IMAGE)
    now = time.time()
    # Only the signing module's clock moves, not the whole process's
    monkeypatch.setattr(signing, "time", SimpleNamespace(time=lambda: now + MAX_AGE_SECONDS - 60))
    assert client.get(address).status_code == 200
    monkeypatch.setattr(signing, "time", SimpleNamespace(time=lambda: now + MAX_AGE_SECONDS + 5))
    assert client.get(address).status_code == 404


def test_an_address_outside_githubs_hosts_is_refused_even_when_signed(client, media):
    for url in (
        "https://evil.example/a.png",
        "http://camo.githubusercontent.com/x",
        "https://github.com/some/page",
        "https://camo.githubusercontent.com@evil.example/x",
    ):
        assert client.get(proxy_url(url)).status_code == 404, url
    assert media.calls == []


def test_a_range_gets_a_partial_answer(client, media):
    response = fetch(client, HTTP_RANGE="bytes=2-5")
    assert response.status_code == 206
    assert body_of(response) == BYTES[2:6]
    assert response["Content-Range"] == "bytes 2-5/10"
    assert response["Content-Length"] == "4"
    assert media.calls == [(IMAGE, "bytes=2-5")]


def test_only_a_plain_single_range_is_passed_on(client, media):
    response = fetch(client, HTTP_RANGE="bytes=0-1,5-9")
    assert response.status_code == 200
    assert media.calls == [(IMAGE, None)]


def test_head_has_the_headers_and_no_body(client, media):
    response = fetch(client, method="head")
    assert response.status_code == 200
    assert response["Content-Length"] == "10"
    assert response["Content-Type"] == "image/png"
    assert response.content == b""
    assert media.closed == 1


def test_only_get_and_head_are_allowed(client, media):
    assert fetch(client, method="post").status_code == 405
    assert media.calls == []


def test_a_file_that_is_not_media_is_never_served(client, media):
    media.content_type = "image/svg+xml"
    assert fetch(client).status_code == 404
    assert media.closed == 1


def test_the_type_is_one_of_the_allowed_ones_without_parameters(client, media):
    media.content_type = "Video/MP4; codecs=avc1"
    assert "video/mp4" in MEDIA_TYPES
    assert fetch(client)["Content-Type"] == "video/mp4"


def test_not_found_is_a_404(client, media):
    media.error = NotFound("gone")
    assert fetch(client).status_code == 404


def test_an_outage_is_a_503(client, media):
    media.error = GitHubUnavailable("down")
    assert fetch(client).status_code == 503


def test_a_signed_out_visitor_goes_to_sign_in(client, use_gateway):
    stub = use_gateway(MediaGateway(make_gateway_for_someone()))
    response = fetch(client)
    assert response.status_code == 302
    assert "/accounts/" in response["Location"]
    assert stub.calls == []
