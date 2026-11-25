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
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings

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


class LiveGateway:
    def __init__(self) -> None:
        self._local = threading.local()

    # ---- the one place that chooses a token

    def token_for(self, repo_full_name: str) -> str | None:
        """The token that reads this repository ("owner/repo", or just an organisation's login
        for organisation calls); None sends no credentials (public data only).

        Live-read local mode: the personal token. Phase 2 replaces this body with App
        installation tokens (plan 6.1) and nothing else here changes."""
        return getattr(settings, "GITHUB_TOKEN", "") or None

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
    ) -> requests.Response:
        """One call, redirects checked by hand. Raises GitHubUnavailable for a connection
        failure, a timeout, a server error, a refused token or a rate limit; otherwise returns
        the response, whatever its status."""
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
        self._raise_for_trouble(response)
        return response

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
        return self._get_repo(full_name, self.token_for(full_name))

    def _get_repo(self, full_name: str, token: str | None) -> RepoInfo:
        owner, repo = _split(full_name)
        return self._repo_info(self._get_json(f"/repos/{owner}/{repo}", token, full_name))

    def read_file(self, full_name: str, path: str, ref: str) -> str | None:
        owner, repo = _split(full_name)
        file_path = _file_path(path)
        if not isinstance(ref, str) or not ref:
            raise NotFound("not a valid ref")
        token = self.token_for(full_name)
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
        owner, repo = _split(full_name)
        response = self._send(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            self.token_for(full_name),
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": 50},
            headers={"If-None-Match": etag} if etag else None,
        )
        if response.status_code == 304:
            return PullPage(pulls=None, etag=etag)
        if response.status_code != 200:
            raise NotFound(full_name)
        rows = self._json(response)
        if not isinstance(rows, list):
            raise GitHubUnavailable("GitHub sent pull requests in an unexpected shape")
        return PullPage(
            pulls=[self._pull_info(row, full_name) for row in rows],
            etag=response.headers.get("ETag"),
        )

    def get_pull(self, full_name: str, number: int) -> PullInfo:
        owner, repo = _split(full_name)
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise NotFound("not a valid pull request number")
        data = self._get_json(
            f"/repos/{owner}/{repo}/pulls/{number}",
            self.token_for(full_name),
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

    # ---- the Gateway interface: identity (phase 2; local modes use the fixtures' people)

    def team_membership(self, org: str, team_slug: str, login: str) -> bool:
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
        owner, repo = _split(full_name)
        if not _LOGIN.fullmatch(login or ""):
            return "none"
        response = self._send(
            "GET",
            f"/repos/{owner}/{repo}/collaborators/{login}/permission",
            self.token_for(full_name),
        )
        if response.status_code == 200:
            data = self._json(response)
            if isinstance(data, dict):
                level = normalise_permission(data.get("role_name"))
                # A custom role has no name of ours: the broad permission still says something
                return level if level != "none" else normalise_permission(data.get("permission"))
            return "none"
        # Not allowed to ask about someone else: ask as the person, who can read their own
        if not user_token:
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
