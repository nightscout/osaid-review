"""The gateway over the real GitHub API (REST, plus a little GraphQL).

The HTTP hygiene (only api.github.com, strict names, timeouts, no retries, clean logs) is the
client's: see `client.py`. This module reads repositories, files, pull request lists and
identity; the reads behind the pull request page are `live_pulls.py`'s, mixed in here.
"""

import base64
import binascii
import re
from datetime import datetime
from typing import Any, BinaryIO
from urllib.parse import quote

from django.conf import settings

from osaid_review import timing
from osaid_review.localmode import LIVE_READ

from . import personal
from .client import (  # noqa: F401  (re-exported: other modules import these from here)
    _NAME,
    API_HOST,
    API_URL,
    MAX_OWNER_REPO_PAGES,
    MAX_PULL_PAGES,
    PULLS_PER_PAGE,
    DownloadTooLarge,
    GitHubClient,
    _name,
    _split,
    github_id,
    logins,
    split_repo,
    valid_name,
)
from .gateway import (
    MAX_PARENTS,
    PUBLIC,
    UNKNOWN,
    CannotCheck,
    GitHubUnavailable,
    NotFound,
    PullInfo,
    PullPage,
    RepoInfo,
    normalise_permission,
)
from .live_pulls import PullReadsMixin

FORK_LIMIT = 100
MAX_ASSIGNABLE_PAGES = 5

_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_COMMIT = re.compile(r"[0-9a-f]{40}")

# What `permissions` of a repository says, highest first, as our levels
_PERMISSION_FLAGS = (
    ("admin", "admin"),
    ("maintain", "maintain"),
    ("push", "write"),
    ("triage", "triage"),
    ("pull", "read"),
)

# Each fork with its parents to MAX_PARENTS (not a connection: still 1 point), so that "Your
# repositories" can tell which forks belong to a project without asking about each parent.
_FORKS_QUERY = """
query {
  viewer {
    login
    repositories(first: 100, ownerAffiliations: OWNER, isFork: true,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        nameWithOwner
        databaseId
        isPrivate
        isFork
        url
        defaultBranchRef { name }
        parent { nameWithOwner parent { nameWithOwner parent { nameWithOwner } } }
        owner { login }
      }
    }
  }
}
"""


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


def _parents(node: dict[str, Any]) -> tuple[str, ...]:
    """The chain of `parent { nameWithOwner parent { ... } }` in a forks query node, nearest
    first. A parent GitHub does not show (null), or a name that is not one, ends it."""
    names: list[str] = []
    parent = node.get("parent")
    while isinstance(parent, dict) and len(names) < MAX_PARENTS:
        name = parent.get("nameWithOwner")
        try:
            split_repo(name)
        except NotFound:
            break
        names.append(name)
        parent = parent.get("parent")
    return tuple(names)


class LiveGateway(PullReadsMixin):
    def __init__(self) -> None:
        super().__init__()
        # (token, login): in this process only, as every token is (osaid_review/caching.py)
        self._login: tuple[str, str] | None = None

    # ---- the one place that chooses a token

    @staticmethod
    def _app_mode() -> bool:
        """Whether reads go through GitHub Apps. In the local mode that uses a personal token
        (live-read) they do not."""
        return getattr(settings, "LOCAL_MODE", None) != LIVE_READ

    def token_for(self, name: str) -> str | None:
        """The token that reads a repository ("owner/repo"), or an organisation (just its
        login, for organisation calls). None means nothing may be sent: the repository is
        unreadable (see `_read_token`). "" asks for no particular repository: None.

        Live-read local mode: the personal token (personal.py: the GitHub CLI's
        session or GITHUB_TOKEN), for everything.

        Otherwise, through the default connection (App A), in this order and no other:

        - an organisation: App A's installation in it, else None;
        - a repository: App A's installation on it, if there is one; else App A's home
          installation, if housekeeping found that it reads public repositories it is not
          installed on (it then reads this one if it is public, and GitHub answers 404 if it is
          not); else GITHUB_READ_TOKEN, if set (a token with public read only); else None.

        Where App A is installed, and what its home installation reads, is what the last
        housekeeping run saved (housekeeping.state): this never asks GitHub.

        Every other piece of code asks here, so this is the one function to change."""
        if not self._app_mode():
            return personal.personal_token() or None
        if not name:
            return None
        from . import apps

        app = apps.default_app()
        if "/" not in name:
            return app.token_for_org(name)
        installed = app.token_for_repo(name)
        if installed:
            return installed
        return self._public_token()

    def visibility(self, full_name: str) -> str:
        """With Apps, a repository App A is not installed on is read with a token that reads
        public repositories only (token_for), so it is PUBLIC or not read at all. One it is
        installed on is what its installation listed at the last housekeeping run
        (housekeeping.state.repo_privacy): UNKNOWN when it was not listed (new since). Without
        Apps (live-read local mode, a personal token), UNKNOWN."""
        if not self._app_mode():
            return UNKNOWN
        from django.core.exceptions import ImproperlyConfigured

        from housekeeping import state

        from . import apps

        try:
            app = apps.default_app()
            installed = app.installation_for_repo(full_name)
        except (ImproperlyConfigured, NotFound):
            return UNKNOWN
        if installed is None:
            return PUBLIC
        return state.repo_privacy(app.creds.name, full_name)

    def _public_token(self) -> str | None:
        """What reads the public repositories App A is not installed on: its home installation,
        if housekeeping found that it reads them; else GITHUB_READ_TOKEN, if set; else None."""
        from . import apps

        app = apps.default_app()
        if app.home_reads_public():
            return app.home_token()
        return getattr(settings, "GITHUB_READ_TOKEN", "") or None

    def _read_token(self, full_name: str) -> str | None:
        """The token for reading a repository's data. With Apps, no token means unreadable."""
        token = self.token_for(full_name)
        if token is None and self._app_mode():
            raise NotFound(full_name)
        return token

    def token_login(self) -> str | None:
        """The login the personal token belongs to (for the confirm page's real-run banner),
        asked once per process. None when there is no token or GitHub will not say."""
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
                github_id=github_id(data.get("id")),
                archived=bool(data.get("archived", False)),
            )
        except (KeyError, TypeError, AttributeError):
            raise GitHubUnavailable("GitHub sent a repository in an unexpected shape") from None

    @staticmethod
    def _pull_info(data: dict[str, Any], repo: str) -> PullInfo:
        try:
            head_repo = (data["head"].get("repo") or {}).get("full_name")
            base = data["base"].get("repo") or {}
            base_repo = base.get("full_name")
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
                requested_reviewers=logins(data.get("requested_reviewers")),
                assignees=logins(data.get("assignees")),
                updated_at=_when(data["updated_at"]),
                created_at=_when(data["created_at"]) if data.get("created_at") else None,
                html_url=data["html_url"],
                state="open" if data.get("state") == "open" else "closed",
                merged=bool(data.get("merged")) or data.get("merged_at") is not None,
                # with no base repository named, `repo` is the name asked: no id to go with it
                repo_id=github_id(base.get("id")) if base_repo else None,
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

    def assignable(self, full_name: str) -> list[str]:
        """Up to MAX_ASSIGNABLE_PAGES pages of 100."""
        owner, repo = _split(full_name)
        pages, _ = self._get_pages(
            f"/repos/{owner}/{repo}/assignees",
            self._read_token(full_name),
            params={"per_page": PULLS_PER_PAGE},
            max_pages=MAX_ASSIGNABLE_PAGES,
        )
        if pages[0].status_code != 200:
            raise NotFound(full_name)
        found: dict[str, None] = {}
        for page in pages:
            rows = self._json(page)
            if not isinstance(rows, list):
                raise GitHubUnavailable("GitHub sent assignees in an unexpected shape")
            found.update(dict.fromkeys(logins(rows)))
        return list(found)

    def list_owner_repos(self, owner: str) -> list[RepoInfo]:
        """Every repository of the organisation (or, when there is no such organisation, the
        user) `owner`, up to MAX_OWNER_REPO_PAGES pages. Read with App A's installation in the
        organisation; where it has none, with what reads public repositories (`_public_token`),
        so only the public ones are listed. NotFound when nothing can read it."""
        if not isinstance(owner, str) or not _LOGIN.fullmatch(owner):
            raise NotFound("not a valid owner")
        token = self.token_for(owner)
        if not token and self._app_mode():
            token = self._public_token()
            if not token:
                raise NotFound(owner)
        for kind in ("orgs", "users"):
            pages, _ = self._get_pages(
                f"/{kind}/{owner}/repos",
                token,
                params={"type": "all", "per_page": PULLS_PER_PAGE},
                max_pages=MAX_OWNER_REPO_PAGES,
            )
            status = pages[0].status_code
            if status == 404:
                continue
            if status != 200:
                self._raise_for_trouble(pages[0])
                raise GitHubUnavailable(f"GitHub answered {status}")
            repos: dict[str, RepoInfo] = {}
            for page in pages:
                rows = self._json(page)
                if not isinstance(rows, list):
                    raise GitHubUnavailable("GitHub sent repositories in an unexpected shape")
                for row in rows:
                    info = self._repo_info(row)
                    repos.setdefault(info.full_name.lower(), info)  # a page can repeat one
            return list(repos.values())
        raise NotFound(owner)

    @timing.timed("github_open_pulls")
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

    def download_tarball(self, full_name: str, sha: str, max_bytes: int, out: BinaryIO) -> None:
        """GitHub's tarball of the repository at a commit, written to `out` as it arrives. The
        API redirects to its download host, which `_download` follows without the token; at most
        `max_bytes` are read."""
        owner, repo = _split(full_name)
        if not isinstance(sha, str) or not _COMMIT.fullmatch(sha):
            raise NotFound("not a commit")
        token = self._read_token(full_name)
        path = f"/repos/{owner}/{repo}/tarball/{sha}"
        if not self._download_to(path, token or "", max_bytes, out):
            raise NotFound(f"{full_name}@{sha}")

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
                parents = _parents(node)
                forks.append(
                    RepoInfo(
                        full_name=node["nameWithOwner"],
                        private=bool(node["isPrivate"]),
                        fork=True,
                        parent=parents[0] if parents else None,
                        default_branch=(node.get("defaultBranchRef") or {}).get("name") or "main",
                        html_url=node["url"],
                        owner=node["owner"]["login"],
                        parents=parents,
                        github_id=github_id(node.get("databaseId")),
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

    def answers_permission(self, full_name: str) -> bool:
        """Where App A is installed on the repository its installation is asked (way 1 below),
        for anyone. Elsewhere only the person's own token can say. Without Apps the personal
        token is asked, for anyone."""
        if not self._app_mode():
            return True
        from django.core.exceptions import ImproperlyConfigured

        from . import apps

        try:
            return apps.default_app().installation_for_repo(full_name) is not None
        except (ImproperlyConfigured, NotFound):
            return False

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
