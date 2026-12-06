"""The HTTP half of the GitHub gateway: one call at a time, with the hygiene in one place.

This is what the live gateway, the GitHub Apps code and the workflow driver all build on.
It knows no endpoint; `live.py` and `live_pulls.py` do.

Hygiene:

- Only https://api.github.com is ever contacted. Owner, repository, login and file path are
  checked against strict patterns before a URL is built, so nothing a person types can change
  the path. A redirect is followed only to api.github.com (GitHub redirects a renamed repository).
- Timeouts of 5 s to connect and 15 s to read. No retries: a rate limit or an outage raises
  GitHubUnavailable and the caller shows what it saved.
- Logs carry the method, the path (no query string) and the status. Never a token, a header or
  a body, and the exceptions carry none either.
- Threads: one `requests.Session` per thread (`threading.local`), no shared mutable state, no
  lock. The token goes on each request, never on the session, because it depends on the
  repository.
"""

import io
import logging
import re
import threading
import time
from typing import Any, BinaryIO
from urllib.parse import parse_qsl, urlsplit

import requests

from osaid_review import timing

from .gateway import GitHubUnavailable, NotFound

logger = logging.getLogger(__name__)

API_URL = "https://api.github.com"
API_HOST = "api.github.com"


# At most this many requests to GitHub's API in flight at once in this process, from every
# thread together (the request threads, the pull request pool, the background sync). A call
# waits for a slot; its timing starts once it has one.
MAX_IN_FLIGHT = 5
_in_flight = threading.BoundedSemaphore(MAX_IN_FLIGHT)


def _download_label(parts) -> str:
    """What a download's call is counted as: its API path, or "[download]" for the blob host
    GitHub redirects to (whose path and query are a pre-signed credential)."""
    return parts.path if parts.hostname == API_HOST else "[download]"


TIMEOUT = (5, 15)
MAX_REDIRECTS = 3
PULLS_PER_PAGE = 100
MAX_PULL_PAGES = 5
MAX_OWNER_REPO_PAGES = 10  # an organisation's repositories, PULLS_PER_PAGE a page
CHUNK = 64 * 1024

_NAME = re.compile(r"[\w.-]+", re.ASCII)


def _name(value: str) -> str:
    """A repository or owner name that is safe in a URL path."""
    if not isinstance(value, str) or not _NAME.fullmatch(value) or set(value) == {"."}:
        raise NotFound("not a valid repository name")
    return value


def _split(full_name: str) -> tuple[str, str]:
    """(owner, repo) of "owner/repo", each checked."""
    if not isinstance(full_name, str) or full_name.count("/") != 1:
        raise NotFound("not a valid repository name")
    owner, repo = full_name.split("/")
    return _name(owner), _name(repo)


# For the other code that talks to GitHub (the workflow driver): the same checks
valid_name = _name
split_repo = _split


def github_id(value: Any) -> int | None:
    """A repository's numeric id as GitHub sent it (REST `id`, GraphQL `databaseId`), or None
    for anything that is not a positive integer."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


# A repository's lists, addressed by name (ours) and by id (GitHub's links to later pages)
_BY_NAME = re.compile(r"/repos/[^/]+/[^/]+(/.*)?")
_BY_ID = re.compile(r"/repositories/[0-9]+(/.*)?")


def _list_part(path: str, pattern: re.Pattern[str]) -> str | None:
    """What follows the repository in `path`, or None when `path` does not match `pattern`."""
    match = pattern.fullmatch(path)
    return (match.group(1) or "") if match else None


class DownloadTooLarge(Exception):
    """A download passed its byte cap and was abandoned."""


class GitHubClient:
    """The HTTP half: one call at a time, the hygiene above, no knowledge of any endpoint."""

    def __init__(self) -> None:
        self._local = threading.local()

    # ---- HTTP

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            # An empty auth keeps requests from adding credentials from a ~/.netrc file
            session.auth = lambda request: request
            self._local.session = session
        return session

    def _send(
        self,
        method: str,
        path: str,
        token: str | None,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        raise_on_trouble: bool = True,
    ) -> requests.Response:
        """One call, redirects checked by hand. Raises GitHubUnavailable for a connection
        failure or a timeout, and (unless `raise_on_trouble` is False, for a caller that wants
        to read the status itself) for a server error, a refused token or a rate limit;
        otherwise returns the response, whatever its status.

        A 401 for an App installation token this process issued, or for the GitHub CLI's token,
        is answered once with a fresh token (the old one was revoked or expired early, or the
        CLI signed in again), and the call is made again. Never twice: a second 401 is the
        answer."""
        kwargs: dict[str, Any] = {"params": params, "headers": headers, "json": json}
        response = self._send_once(method, path, token, **kwargs)
        if response.status_code == 401 and token:
            from . import apps, personal  # a 401 is rare, and apps imports this module

            fresh = apps.renew_token(token) or personal.renew(token)
            if fresh:
                response = self._send_once(method, path, fresh, **kwargs)
        if raise_on_trouble:
            self._raise_for_trouble(response)
        return response

    def _send_once(
        self,
        method: str,
        path: str,
        token: str | None,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
    ) -> requests.Response:
        """One call without the 401 renewal or the trouble check: see `_send`."""
        url = f"{API_URL}{path}"
        all_headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "osaid-review",
            **(headers or {}),
        }
        if token:
            all_headers["Authorization"] = f"Bearer {token}"
        for _ in range(MAX_REDIRECTS + 1):
            logged = urlsplit(url).path
            try:
                with _in_flight:
                    started = time.perf_counter()
                    response = self._session().request(
                        method,
                        url,
                        params=params,
                        headers=all_headers,
                        json=json,
                        timeout=TIMEOUT,
                        allow_redirects=False,
                    )
            except requests.RequestException as exc:
                took = time.perf_counter() - started
                timing.record_github(method, logged, None, took)
                logger.warning(
                    "github %s %s failed: %s in %.0f ms",
                    method,
                    logged,
                    type(exc).__name__,
                    took * 1000,
                )
                raise GitHubUnavailable(
                    f"GitHub could not be reached ({type(exc).__name__})"
                ) from None
            took = time.perf_counter() - started
            status = response.status_code
            timing.record_github(method, logged, status, took)
            (logger.debug if status < 400 else logger.info)(
                "github %s %s -> %s in %.0f ms", method, logged, status, took * 1000
            )
            if status in (301, 302, 307, 308) and method == "GET":
                target = urlsplit(response.headers.get("Location", ""))
                if target.scheme != "https" or target.hostname != API_HOST or target.port:
                    raise GitHubUnavailable("GitHub redirected somewhere other than its API")
                url, params = response.headers["Location"], None
                continue
            break
        else:
            raise GitHubUnavailable("GitHub redirected too many times")
        return response

    @staticmethod
    def _next_link(response: requests.Response, path: str) -> tuple[str, dict[str, str]] | None:
        """The path and query of the `rel="next"` page, if it is on the API and the same list.

        GitHub links later pages by the repository's numeric id (`/repositories/<id>/pulls`)
        rather than its name (`/repos/<owner>/<repo>/pulls`). Either is the same list when the
        rest of the path matches; only the query is taken from the link, and the next request
        goes to our own path, checked as it was."""
        link = (response.links.get("next") or {}).get("url")
        if not link:
            return None
        target = urlsplit(link)
        if target.scheme != "https" or target.hostname != API_HOST or target.port:
            raise GitHubUnavailable("GitHub linked to a page somewhere other than its API")
        if target.path != path:
            theirs, ours = _list_part(target.path, _BY_ID), _list_part(path, _BY_NAME)
            if theirs is None or theirs != ours:
                raise GitHubUnavailable("GitHub linked to an unexpected page")
        return path, dict(parse_qsl(target.query))

    def _get_pages(
        self,
        path: str,
        token: str | None,
        *,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
        max_pages: int,
    ) -> tuple[list[requests.Response], bool]:
        """GET a list and follow `Link: rel="next"` up to `max_pages` pages. `headers` go on the
        first request only. Returns the responses (the first may be any status; the rest are
        200s) and whether the list ended, rather than being cut off by the cap or a page that
        would not load."""
        response = self._send("GET", path, token, params=params, headers=headers)
        pages = [response]
        while response.status_code == 200:
            following = self._next_link(response, path)
            if following is None:
                return pages, True
            if len(pages) >= max_pages:
                return pages, False
            response = self._send("GET", following[0], token, params=following[1])
            if response.status_code != 200:
                return pages, False
            pages.append(response)
        return pages, True

    def _open_download(self, path: str, token: str) -> requests.Response | None:
        """A file GitHub serves by redirecting to a pre-signed address on another host: the
        open, streaming 200 response, which the caller must close.

        The first call is to the API with the token; the redirect is followed without any
        credential, to an https host (not an address or an unqualified name). None when GitHub
        says it is gone (404, 410). Anything else unexpected is GitHubUnavailable."""
        url = f"{API_URL}{path}"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            try:
                # The slot is held until the headers arrive; the body streams after
                with _in_flight:
                    started = time.perf_counter()
                    response = self._session().request(
                        "GET",
                        url,
                        headers={
                            "Accept": "application/vnd.github+json",
                            "X-GitHub-Api-Version": "2022-11-28",
                            "User-Agent": "osaid-review",
                            **headers,
                        },
                        timeout=TIMEOUT,
                        allow_redirects=False,
                        stream=True,
                    )
            except requests.RequestException as exc:
                took = time.perf_counter() - started
                timing.record_github("GET", _download_label(parts), None, took)
                logger.warning(
                    "github GET %s failed: %s in %.0f ms",
                    parts.path,
                    type(exc).__name__,
                    took * 1000,
                )
                raise GitHubUnavailable(
                    f"GitHub could not be reached ({type(exc).__name__})"
                ) from None
            took = time.perf_counter() - started
            keep_open = False
            try:
                status = response.status_code
                timing.record_github("GET", _download_label(parts), status, took)
                # The path only for the API; for the blob host only the host: the path and
                # query of a pre-signed address are not for logs.
                logger.info(
                    "github GET %s -> %s in %.0f ms",
                    parts.path if parts.hostname == API_HOST else f"[{parts.hostname}]",
                    status,
                    took * 1000,
                )
                if status in (301, 302, 303, 307, 308):
                    url = response.headers.get("Location", "")
                    if not _is_safe_download_host(url):
                        raise GitHubUnavailable("GitHub redirected somewhere it should not")
                    headers = {}  # the pre-signed address is the credential
                    continue
                if status in (404, 410):
                    return None
                if status != 200:
                    self._raise_for_trouble(response)
                    raise GitHubUnavailable(f"GitHub answered {status}")
                keep_open = True
                return response
            finally:
                if not keep_open:
                    response.close()
        raise GitHubUnavailable("GitHub redirected too many times")

    def _download(self, path: str, token: str, max_bytes: int) -> bytes | None:
        """A file served by `_open_download`, whole. At most `max_bytes` are read: more raises
        DownloadTooLarge. None when GitHub says it is gone."""
        out = io.BytesIO()
        return out.getvalue() if self._download_to(path, token, max_bytes, out) else None

    def _download_to(self, path: str, token: str, max_bytes: int, out: BinaryIO) -> bool:
        """A file served by `_open_download`, written to `out` as it arrives. At most `max_bytes`
        are read: more raises DownloadTooLarge. False when GitHub says it is gone (nothing is
        written then)."""
        response = self._open_download(path, token)
        if response is None:
            return False
        try:
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > max_bytes:
                raise DownloadTooLarge("download is larger than the limit")
            read = 0
            try:
                for chunk in response.iter_content(CHUNK):
                    read += len(chunk)
                    if read > max_bytes:
                        raise DownloadTooLarge("download is larger than the limit")
                    out.write(chunk)
            except requests.RequestException as exc:
                raise GitHubUnavailable(
                    f"the download was interrupted ({type(exc).__name__})"
                ) from None
            return True
        finally:
            response.close()

    def _download_tail(
        self, path: str, token: str, keep_bytes: int, max_read: int
    ) -> tuple[bytes, bool] | None:
        """The last `keep_bytes` of a file served by `_open_download`, and whether more came
        before them. Reading stops after `max_read` bytes in all (what has been read so far is
        the tail then: a huge log is not worth waiting for). None when GitHub says it is gone."""
        response = self._open_download(path, token)
        if response is None:
            return None
        try:
            tail, total = b"", 0
            try:
                for chunk in response.iter_content(CHUNK):
                    total += len(chunk)
                    tail = (tail + chunk)[-keep_bytes:]
                    if total >= max_read:
                        break
            except requests.RequestException as exc:
                raise GitHubUnavailable(
                    f"the download was interrupted ({type(exc).__name__})"
                ) from None
            return tail, total > len(tail)
        finally:
            response.close()

    @staticmethod
    def _raise_for_trouble(response: requests.Response) -> None:
        status = response.status_code
        if status in (403, 429) and (
            response.headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in response.headers
        ):
            raise GitHubUnavailable("GitHub rate limit reached")
        if status >= 500:
            raise GitHubUnavailable(f"GitHub answered {status}")
        if status == 401:
            raise GitHubUnavailable("GitHub did not accept the credentials (401)")
        if status == 429:
            raise GitHubUnavailable("GitHub rate limit reached")

    @staticmethod
    def _json(response: requests.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            raise GitHubUnavailable("GitHub sent a reply that is not JSON") from None

    def _get_json(
        self,
        path: str,
        token: str | None,
        what: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """GET a JSON document; any status but 200 means `what` is not there for us."""
        response = self._send("GET", path, token, params=params)
        if response.status_code != 200:
            raise NotFound(what)
        return self._json(response)


def _is_safe_download_host(url: str) -> bool:
    """An https address with a real host name: no credentials in it, no IP literal, no
    unqualified or local name. The host is otherwise GitHub's to choose (its pre-signed blob
    storage), and no credential is sent there."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        return False
    if "." not in host or host.endswith(".local") or host.replace(".", "").isdigit():
        return False
    return ":" not in host and host.lower() != "localhost"
