"""The gateway over the real GitHub API (REST, plus one GraphQL query).

Hygiene, in one place:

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

import base64
import binascii
import logging
import re
import threading
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import requests
from django.conf import settings

from osaid_review.localmode import LIVE_READ, LIVE_RUNS

from .gateway import (
    CannotCheck,
    GitHubUnavailable,
    NotFound,
    PullInfo,
    PullPage,
    RepoInfo,
    normalise_permission,
)

logger = logging.getLogger(__name__)

API_URL = "https://api.github.com"
API_HOST = "api.github.com"
TIMEOUT = (5, 15)
MAX_REDIRECTS = 3
FORK_LIMIT = 100
PULLS_PER_PAGE = 100
MAX_PULL_PAGES = 5
CHUNK = 64 * 1024

_NAME = re.compile(r"[\w.-]+", re.ASCII)
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")

# What `permissions` of a repository says, highest first, as our levels
_PERMISSION_FLAGS = (
    ("admin", "admin"),
    ("maintain", "maintain"),
    ("push", "write"),
    ("triage", "triage"),
    ("pull", "read"),
)

_FORKS_QUERY = """
query {
  viewer {
    login
    repositories(first: 100, ownerAffiliations: OWNER, isFork: true,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        nameWithOwner
        isPrivate
        isFork
        url
        defaultBranchRef { name }
        parent { nameWithOwner }
        owner { login }
      }
    }
  }
}
"""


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


def _file_path(path: str) -> str:
    """A path inside a repository, percent-encoded, with no empty, "." or ".." segment."""
    if not isinstance(path, str) or not path:
        raise NotFound("not a valid file path")
    segments = path.split("/")
    if any(not _NAME.fullmatch(s) or set(s) == {"."} for s in segments):
        raise NotFound("not a valid file path")
    return "/".join(quote(s, safe="") for s in segments)


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value)


# For the other code that talks to GitHub (the workflow driver): the same checks
valid_name = _name
split_repo = _split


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

        A 401 for an App installation token this process issued is answered once with a fresh
        token (the old one was revoked or expired early), and the call is made again. Never
        twice: a second 401 is the answer."""
        kwargs: dict[str, Any] = {"params": params, "headers": headers, "json": json}
        response = self._send_once(method, path, token, **kwargs)
        if response.status_code == 401 and token:
            from . import apps  # a 401 is rare, and apps imports this module

            fresh = apps.renew_token(token)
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
                logger.warning("github %s %s failed: %s", method, logged, type(exc).__name__)
                raise GitHubUnavailable(
                    f"GitHub could not be reached ({type(exc).__name__})"
                ) from None
            status = response.status_code
            (logger.debug if status < 400 else logger.info)(
                "github %s %s -> %s", method, logged, status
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
        """The path and query of the `rel="next"` page, if it is on the API and the same path."""
        link = (response.links.get("next") or {}).get("url")
        if not link:
            return None
        target = urlsplit(link)
        if target.scheme != "https" or target.hostname != API_HOST or target.port:
            raise GitHubUnavailable("GitHub linked to a page somewhere other than its API")
        if target.path != path:
            raise GitHubUnavailable("GitHub linked to an unexpected page")
        return target.path, dict(parse_qsl(target.query))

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

    def _download(self, path: str, token: str, max_bytes: int) -> bytes | None:
        """A file GitHub serves by redirecting to a pre-signed address on another host.

        The first call is to the API with the token; the redirect is followed without any
        credential, to an https host (not an address or an unqualified name). At most
        `max_bytes` are read: more raises DownloadTooLarge. None when GitHub says it is gone (404,
        410). Anything else unexpected is GitHubUnavailable.
        """
        url, headers = f"{API_URL}{path}", {"Authorization": f"Bearer {token}"}
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            try:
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
                logger.warning("github GET %s failed: %s", parts.path, type(exc).__name__)
                raise GitHubUnavailable(
                    f"GitHub could not be reached ({type(exc).__name__})"
                ) from None
            try:
                status = response.status_code
                # The path only for the API; for the blob host only the host: the path and
                # query of a pre-signed address are not for logs.
                logger.info(
                    "github GET %s -> %s",
                    parts.path if parts.hostname == API_HOST else f"[{parts.hostname}]",
                    status,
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
                declared = response.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    raise DownloadTooLarge("download is larger than the limit")
                out = bytearray()
                try:
                    for chunk in response.iter_content(CHUNK):
                        out += chunk
                        if len(out) > max_bytes:
                            raise DownloadTooLarge("download is larger than the limit")
                except requests.RequestException as exc:
                    raise GitHubUnavailable(
                        f"the download was interrupted ({type(exc).__name__})"
                    ) from None
                return bytes(out)
            finally:
                response.close()
        raise GitHubUnavailable("GitHub redirected too many times")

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


class LiveGateway(GitHubClient):
    def __init__(self) -> None:
        super().__init__()
        self._login: tuple[str, str] | None = None  # (token, login)

    # ---- the one place that chooses a token

    @staticmethod
    def _app_mode() -> bool:
        """Whether reads go through GitHub Apps. In the local modes that use a personal token
        (live-read, live-runs) they do not."""
        return getattr(settings, "LOCAL_MODE", None) not in (LIVE_READ, LIVE_RUNS)

    def token_for(self, name: str) -> str | None:
        """The token that reads a repository ("owner/repo"), or an organisation (just its
        login, for organisation calls). None means nothing may be sent: the repository is
        unreadable (see `_read_token`). "" asks for no particular repository: None.

        Live-read and live-runs local modes: the personal token, for everything.

        Otherwise, through the default connection (App A), in this order and no other:

        - an organisation: App A's installation in it, else None;
        - a repository: App A's installation on it, if there is one; else, for a public
          repository, App A's home installation; else GITHUB_READ_TOKEN, if set (a token with
          public read only, for the case where installation tokens cannot read public
          repositories outside their installation); else None.

        Every other piece of code asks here, so this is the one function to change."""
        if not self._app_mode():
            return getattr(settings, "GITHUB_TOKEN", "") or None
        if not name:
            return None
        from . import apps

        app = apps.default_app()
        if "/" not in name:
            return app.token_for_org(name)
        installed = app.token_for_repo(name)
        if installed:
            return installed
        if app.creds.installation_id and app.home_reads_public(name):
            return app.home_token()
        return getattr(settings, "GITHUB_READ_TOKEN", "") or None

    def _read_token(self, full_name: str) -> str | None:
        """The token for reading a repository's data. With Apps, no token means unreadable."""
        token = self.token_for(full_name)
        if token is None and self._app_mode():
            raise NotFound(full_name)
        return token

    def token_login(self) -> str | None:
        """The login the personal token belongs to (for the live-runs banner), asked once per
        process. None when there is no token or GitHub will not say."""
        token = self.token_for("")
        if not token:
            return None
        if self._login is not None and self._login[0] == token:
            return self._login[1]
        try:
            me = self._get_json("/user", token, "the token's user")
        except (NotFound, GitHubUnavailable):
            return None
        login = me.get("login") if isinstance(me, dict) else None
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            return None
        self._login = (token, login)
        return login

    # ---- mapping GitHub's shapes to ours

    @staticmethod
    def _repo_info(data: dict[str, Any]) -> RepoInfo:
        try:
            parent = data.get("parent") or {}
            return RepoInfo(
                full_name=data["full_name"],
                private=bool(data["private"]),
                fork=bool(data["fork"]),
                parent=parent.get("full_name"),
                default_branch=data.get("default_branch") or "main",
                html_url=data["html_url"],
                owner=data["owner"]["login"],
            )
        except (KeyError, TypeError, AttributeError):
            raise GitHubUnavailable("GitHub sent a repository in an unexpected shape") from None

    @staticmethod
    def _pull_info(data: dict[str, Any], repo: str) -> PullInfo:
        try:
            head_repo = (data["head"].get("repo") or {}).get("full_name")
            base_repo = (data["base"].get("repo") or {}).get("full_name")
            return PullInfo(
                repo=base_repo or repo,
                number=int(data["number"]),
                title=data.get("title") or "",
                body=data.get("body") or "",
                author_login=(data.get("user") or {}).get("login") or "ghost",
                author_association=data.get("author_association") or "NONE",
                draft=bool(data.get("draft", False)),
                head_ref=data["head"]["ref"],
                head_sha=data["head"]["sha"],
                head_repo=head_repo,
                base_ref=data["base"]["ref"],
                labels=tuple(label["name"] for label in data.get("labels") or []),
                updated_at=_when(data["updated_at"]),
                html_url=data["html_url"],
                state="open" if data.get("state") == "open" else "closed",
                merged=bool(data.get("merged")) or data.get("merged_at") is not None,
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            raise GitHubUnavailable("GitHub sent a pull request in an unexpected shape") from None

    # ---- the Gateway interface: data

    def get_repo(self, full_name: str) -> RepoInfo:
        return self._get_repo(full_name, self._read_token(full_name))

    def _get_repo(self, full_name: str, token: str | None) -> RepoInfo:
        owner, repo = _split(full_name)
        return self._repo_info(self._get_json(f"/repos/{owner}/{repo}", token, full_name))

    def read_file(self, full_name: str, path: str, ref: str) -> str | None:
        owner, repo = _split(full_name)
        file_path = _file_path(path)
        if not isinstance(ref, str) or not ref:
            raise NotFound("not a valid ref")
        token = self._read_token(full_name)
        api_path = f"/repos/{owner}/{repo}/contents/{file_path}"
        response = self._send("GET", api_path, token, params={"ref": ref})
        if response.status_code != 200:
            return None
        data = self._json(response)
        if not isinstance(data, dict) or data.get("type") != "file":
            return None  # a directory, a submodule or a link
        if data.get("encoding") != "base64":
            # Too large for GitHub to inline: ask for the raw text
            raw = self._send(
                "GET",
                api_path,
                token,
                params={"ref": ref},
                headers={"Accept": "application/vnd.github.raw+json"},
            )
            return raw.text if raw.status_code == 200 else None
        try:
            return base64.b64decode(data.get("content") or "").decode("utf-8", errors="replace")
        except (binascii.Error, ValueError):
            raise GitHubUnavailable("GitHub sent a file that could not be decoded") from None

    def list_open_pulls(self, full_name: str, etag: str | None) -> PullPage:
        """The open pull requests, most recently updated first, following `Link: rel="next"`
        for up to MAX_PULL_PAGES pages of 100. The ETag goes on the first request only: a 304
        there means not modified. (A change that leaves page 1 as it was, such as the closing
        of a pull request that sits on a later page, is seen once page 1 changes or the copy
        is refreshed without the ETag.) `complete` is False when the cap cut the list short."""
        owner, repo = _split(full_name)
        pages, complete = self._get_pages(
            f"/repos/{owner}/{repo}/pulls",
            self._read_token(full_name),
            params={
                "state": "open",
                "sort": "updated",
                "direction": "desc",
                "per_page": PULLS_PER_PAGE,
            },
            headers={"If-None-Match": etag} if etag else None,
            max_pages=MAX_PULL_PAGES,
        )
        first = pages[0]
        if first.status_code == 304:
            return PullPage(pulls=None, etag=etag)
        if first.status_code != 200:
            raise NotFound(full_name)
        pulls: dict[int, PullInfo] = {}
        for page in pages:
            rows = self._json(page)
            if not isinstance(rows, list):
                raise GitHubUnavailable("GitHub sent pull requests in an unexpected shape")
            for row in rows:
                info = self._pull_info(row, full_name)
                pulls.setdefault(info.number, info)  # a page can repeat one that moved
        return PullPage(
            pulls=list(pulls.values()), etag=first.headers.get("ETag"), complete=complete
        )

    def get_pull(self, full_name: str, number: int) -> PullInfo:
        owner, repo = _split(full_name)
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise NotFound("not a valid pull request number")
        data = self._get_json(
            f"/repos/{owner}/{repo}/pulls/{number}",
            self._read_token(full_name),
            f"{full_name}#{number}",
        )
        return self._pull_info(data, full_name)

    def user_forks(self, login: str, user_token: str | None) -> list[RepoInfo]:
        """The forks owned by whoever the token belongs to: `user_token` when given, else the
        personal token. (In live-read local mode the signed-in user is invented, so `login` is
        not used; with a person's own token the two are the same.) Only forks are returned, as
        the fixture gateway does."""
        token = user_token or self.token_for("")
        if not token:
            return []
        forks = self._forks_by_graphql(token)
        if forks:
            return forks
        return self._forks_by_rest(token)

    def _forks_by_graphql(self, token: str) -> list[RepoInfo] | None:
        """None when the query failed or said nothing useful."""
        try:
            response = self._send("POST", "/graphql", token, json={"query": _FORKS_QUERY})
            if response.status_code != 200:
                return None
            body = self._json(response)
        except GitHubUnavailable:
            return None
        try:
            nodes = body["data"]["viewer"]["repositories"]["nodes"]
            forks = []
            for node in nodes:
                if not node or not node.get("isFork"):
                    continue
                parent = (node.get("parent") or {}).get("nameWithOwner")
                forks.append(
                    RepoInfo(
                        full_name=node["nameWithOwner"],
                        private=bool(node["isPrivate"]),
                        fork=True,
                        parent=parent,
                        default_branch=(node.get("defaultBranchRef") or {}).get("name") or "main",
                        html_url=node["url"],
                        owner=node["owner"]["login"],
                    )
                )
            return forks[:FORK_LIMIT]
        except (KeyError, TypeError, AttributeError):
            return None

    def _forks_by_rest(self, token: str) -> list[RepoInfo]:
        """The token owner's repositories, then one call per fork for its parent."""
        me = self._get_json("/user", token, "the token's user")
        login = me.get("login") if isinstance(me, dict) else None
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            raise GitHubUnavailable("GitHub did not say who the token belongs to")
        rows = self._get_json(
            f"/users/{login}/repos", token, login, params={"type": "owner", "per_page": 100}
        )
        if not isinstance(rows, list):
            raise GitHubUnavailable("GitHub sent repositories in an unexpected shape")
        forks: list[RepoInfo] = []
        for row in rows:
            if len(forks) >= FORK_LIMIT:
                break
            if not isinstance(row, dict) or not row.get("fork"):
                continue
            try:
                forks.append(self._get_repo(row["full_name"], token))
            except (NotFound, KeyError):
                continue
        return forks

    # ---- the Gateway interface: identity (local modes with invented people use the fixtures')

    def team_membership(self, org: str, team_slug: str, login: str) -> bool:
        """Whether `login` is an active member of the team, read with App A's installation in
        the organisation. CannotCheck when the App is not installed there."""
        org, slug = _name(org), _name(team_slug)
        if not _LOGIN.fullmatch(login or ""):
            return False
        token = self.token_for(org)
        if not token:
            raise CannotCheck(f"osaid-review has no access to {org}")
        response = self._send("GET", f"/orgs/{org}/teams/{slug}/memberships/{login}", token)
        if response.status_code == 200:
            data = self._json(response)
            return isinstance(data, dict) and data.get("state") == "active"
        if response.status_code == 404:
            return False
        raise CannotCheck(f"osaid-review cannot read the teams of {org}")

    def repo_permission(self, full_name: str, login: str, user_token: str | None) -> str:
        """The person's permission on the repository, one of PERMISSION_LEVELS (plan 6.3).

        Way 1, where App A is installed on the repository: ask as the installation about the
        person. Way 2, where it is not: ask GitHub for the repository as the person, with their
        own token, and read `permissions`. That is the one branch below, and
        settings.ACCESS_PERMISSION_VIA_USER_TOKEN switches it off if GitHub turns out to report
        reduced permissions for a GitHub App's user token. Then, with no installation, the
        answer is "none"."""
        owner, repo = _split(full_name)
        if not _LOGIN.fullmatch(login or ""):
            return "none"
        if self._app_mode():
            from . import apps

            installed = apps.default_app().token_for_repo(full_name)
        else:
            installed = self.token_for(full_name)
        if installed:
            response = self._send(
                "GET", f"/repos/{owner}/{repo}/collaborators/{login}/permission", installed
            )
            if response.status_code == 200:
                data = self._json(response)
                if isinstance(data, dict):
                    level = normalise_permission(data.get("role_name"))
                    # A custom role has no name of ours: the broad permission still says something
                    return (
                        level if level != "none" else normalise_permission(data.get("permission"))
                    )
                return "none"
            # Not allowed to ask about someone else: fall through to asking as the person
        if not user_token or not getattr(settings, "ACCESS_PERMISSION_VIA_USER_TOKEN", True):
            return "none"
        response = self._send("GET", f"/repos/{owner}/{repo}", user_token)
        if response.status_code != 200:
            return "none"
        data = self._json(response)
        permissions = data.get("permissions") if isinstance(data, dict) else None
        for flag, level in _PERMISSION_FLAGS:
            if isinstance(permissions, dict) and permissions.get(flag):
                return level
        return "none"
