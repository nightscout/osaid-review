"""The media proxy: images and videos from descriptions and comments, served by this app.

A pull request's text is written by strangers, and the browser would fetch whatever address it
names, telling that host who reads the page. So the sanitiser rewrites every image and video
address GitHub itself hosts to `/media/?u=<address>&s=<signature>`, and drops every other. This
view checks the signature (so it cannot be used to fetch an address a page did not offer), asks
the gateway for the file (no credential is sent) and streams it back with headers that stop it
from ever acting as a page.
"""

import re
from collections.abc import Iterator
from urllib.parse import quote

from django.core.signing import BadSignature, TimestampSigner
from django.http import Http404, HttpRequest, HttpResponse, StreamingHttpResponse
from django.views.decorators.http import require_safe

from github import GitHubUnavailable, NotFound, get_gateway
from github.gateway import MEDIA_TYPES, Media, media_url_allowed

SALT = "osaid-review.media"
MAX_AGE_SECONDS = 24 * 3600
PATH = "/media/"
# One range only, as a browser sends it for a video: "bytes=0-", "bytes=100-199", "bytes=-500"
_RANGE = re.compile(r"bytes=\d*-\d*")


def _signer() -> TimestampSigner:
    return TimestampSigner(salt=SALT)


def proxy_url(url: str) -> str:
    """The address on this app that serves `url`. The signature carries the time it was made
    and stops working after a day."""
    signed = _signer().sign(url)  # "<url>:<time>:<mac>"
    signature = signed[len(url) + 1 :]
    return f"{PATH}?u={quote(url, safe='')}&s={quote(signature, safe='')}"


def _verified_url(request: HttpRequest) -> str:
    """The address the request asks for, if its signature is good and it may be fetched; else a
    404 (never a hint of which part was wrong)."""
    url = request.GET.get("u", "")
    signature = request.GET.get("s", "")
    if not url or not signature:
        raise Http404
    try:
        _signer().unsign(f"{url}:{signature}", max_age=MAX_AGE_SECONDS)
    except BadSignature:  # includes SignatureExpired
        raise Http404 from None
    if not media_url_allowed(url):
        raise Http404
    return url


def _stream(media: Media) -> Iterator[bytes]:
    """The file's bytes, closing the connection to GitHub however the response ends."""
    try:
        yield from media.chunks
    finally:
        media.close()


def _content_type(media: Media) -> str:
    kind = media.content_type.split(";")[0].strip().lower()
    if kind not in MEDIA_TYPES:
        media.close()
        raise Http404
    return kind


def _response(media: Media, kind: str, *, head: bool) -> HttpResponse:
    if head:
        media.close()
        response: HttpResponse = HttpResponse(status=200 if media.status != 206 else 206)
    else:
        response = StreamingHttpResponse(_stream(media), status=206 if media.status == 206 else 200)
    response["Content-Type"] = kind
    if media.length is not None:
        response["Content-Length"] = str(media.length)
    if media.status == 206 and media.content_range:
        response["Content-Range"] = media.content_range
    response["Accept-Ranges"] = "bytes"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Content-Disposition"] = "inline"
    response["Cache-Control"] = "private, max-age=600"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@require_safe
def media_proxy(request: HttpRequest) -> HttpResponse:
    url = _verified_url(request)
    requested = request.headers.get("Range", "")
    byte_range = requested if _RANGE.fullmatch(requested) else None
    try:
        media = get_gateway().fetch_media(url, byte_range)
    except NotFound:
        raise Http404 from None
    except GitHubUnavailable:
        return HttpResponse(
            "GitHub cannot be reached just now.", status=503, content_type="text/plain"
        )
    return _response(media, _content_type(media), head=request.method == "HEAD")
