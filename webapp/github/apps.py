"""GitHub Apps: one client per connection, the App's JWT, installation tokens and lookups.

A connection is an App registered in the config by name (registry.Connection). Its credentials
come from the environment, named after it (`<NAME>` upper-cased, "-" written "_"):

    CONN_<NAME>_APP_ID           the App's id
    CONN_<NAME>_PRIVATE_KEY      its private key, PEM (a literal "\\n" stands for a newline)
    CONN_<NAME>_INSTALLATION_ID  optional: the one installation the connection always uses

The default connection (App A) also has GITHUB_APP_CLIENT_ID, GITHUB_APP_CLIENT_SECRET (the
sign-in, see accounts/) and GITHUB_APP_SLUG. App A is installed in several places; which
installation covers a repository or an organisation is what housekeeping last found
(housekeeping.state), never asked of GitHub on a page view. Its CONN_<NAME>_INSTALLATION_ID is its
"home" installation.

Hygiene is the HTTP client's (github.live.GitHubClient): only api.github.com, timeouts of 5 s
and 15 s, and logs of method, path and status only. This module adds that no token, key, JWT or
response body is ever logged or put in an exception message, that installation tokens live only
in this process's memory, and that every cache is safe to use from the pull request thread pool.

Which installation covers a repository or organisation, and whether the home installation reads
public repositories it is not installed on, are facts about GitHub, the same for every process
and every person: manage.py housekeeping asks GitHub every 6 hours (`list_installations`,
`probe_home_reads_public`) and saves the answers in the database, and everything else reads
them there.
"""

import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import jwt
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from django.core.exceptions import ImproperlyConfigured

from osaid_review import timing
from osaid_review.localmode import connection_env_prefix

from .gateway import GitHubUnavailable
from .live import GitHubClient, split_repo, valid_name

logger = logging.getLogger(__name__)

JWT_BACKDATE = 60  # the JWT's iat, seconds in the past, against clock skew
JWT_LIFETIME = 9 * 60  # GitHub allows ten minutes
TOKEN_REFRESH_MARGIN = 5 * 60  # an installation token is renewed this long before it expires
PAGE_SIZE = 100  # the most GitHub gives per page
MAX_PAGES = 50  # 5000 installations or repositories: more is a mistake, not a page
RETIRED_TOKENS = 64  # how many replaced tokens are remembered, so a late 401 can still be renewed


def now() -> float:
    """The clock the caches and the JWT go by (a function so tests can move it)."""
    return time.time()


# ---------------------------------------------------------------- credentials


@dataclass(frozen=True)
class Credentials:
    name: str
    app_id: str
    private_key: str = field(repr=False)
    installation_id: int | None = None


def _variables(name: str) -> tuple[str, str, str]:
    prefix = connection_env_prefix(name)
    return f"{prefix}APP_ID", f"{prefix}PRIVATE_KEY", f"{prefix}INSTALLATION_ID"


def _clean_pem(raw: str) -> str:
    return raw.replace("\\n", "\n").strip()


# Keys already read and found sound, by their PEM text. Reading an RSA key checks its numbers,
# which takes tens of milliseconds of CPU and holds the interpreter lock all that time, so no
# other thread of the worker runs meanwhile. credentials() runs on every GitHub lookup (several
# dozen in one access check), so each key is read once per process and its text remembered
# here. A key that fails is not remembered, so it fails again with the same message, and a
# key changed in the environment has new text and is read again.
_sound_keys: set[str] = set()
_sound_keys_lock = threading.Lock()
SOUND_KEYS = 16  # more different keys than this in one process is a mistake: start again


def check_private_key(variable: str, raw: str) -> str:
    """The key as PEM text, or ImproperlyConfigured naming `variable` (never the key). Each key
    is read once per process (see _sound_keys)."""
    pem = _clean_pem(raw)
    with _sound_keys_lock:
        if pem in _sound_keys:
            return pem
    try:
        load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError):
        raise ImproperlyConfigured(f"{variable} is not a readable PEM private key.") from None
    with _sound_keys_lock:
        if len(_sound_keys) >= SOUND_KEYS:
            _sound_keys.clear()
        _sound_keys.add(pem)
    return pem


def missing_variables(name: str, installation: bool = False) -> list[str]:
    """The names (never the values) of the connection's required variables that are not set.
    `installation` also requires its fixed installation, as a connection that starts runs does."""
    app_id, key, installation_id = _variables(name)
    needed = [app_id, key, *([installation_id] if installation else [])]
    return [v for v in needed if not (os.environ.get(v) or "").strip()]


def credentials(name: str) -> Credentials:
    """The connection's credentials, read from the environment now. Raises ImproperlyConfigured,
    naming the variables, when they are missing or malformed."""
    missing = missing_variables(name)
    if missing:
        raise ImproperlyConfigured(
            f"The GitHub App connection {name!r} is not configured: set {', '.join(missing)}."
        )
    app_id_var, key_var, installation_var = _variables(name)
    app_id = os.environ[app_id_var].strip()
    pem = check_private_key(key_var, os.environ[key_var])
    raw_installation = (os.environ.get(installation_var) or "").strip()
    installation_id = None
    if raw_installation:
        if not raw_installation.isdigit():
            raise ImproperlyConfigured(f"{installation_var} must be a number.")
        installation_id = int(raw_installation)
    return Credentials(name, app_id, pem, installation_id)


# ---------------------------------------------------------------- the client


class GitHubApp(GitHubClient):
    """One App (one connection). Methods that ask GitHub raise GitHubUnavailable; none returns
    or logs a secret except `installation_token`, whose result is for the caller to use."""

    def __init__(self, creds: Credentials) -> None:
        super().__init__()
        self.creds = creds
        # Re-entrant: a 401 inside a fetch asks `renew`, which takes this lock again (finds nothing)
        self._token_lock = threading.RLock()
        # Tokens stay in this process's memory, never in Django's cache: a shared cache server
        # (Redis, memcached) usually has no authentication or encryption, so a token there could
        # be read by anything on its network. Each process asks GitHub for its own.
        self._tokens: dict[int, tuple[str, float]] = {}  # installation -> (token, expires_at)
        self._retired: OrderedDict[str, int] = OrderedDict()  # replaced token -> installation
        self._signing_key: Any = None  # the key read once, for every JWT (see app_jwt)

    # ---- the App itself

    def app_jwt(self, at: float | None = None) -> str:
        at = now() if at is None else at
        claims = {
            "iat": int(at) - JWT_BACKDATE,
            "exp": int(at) + JWT_LIFETIME,
            "iss": self.creds.app_id,
        }
        # Given the PEM text, PyJWT would read the key again for every JWT; read it once.
        if self._signing_key is None:
            self._signing_key = load_pem_private_key(self.creds.private_key.encode(), password=None)
        return jwt.encode(claims, self._signing_key, algorithm="RS256")

    def _as_app(self, method: str, path: str) -> Any:
        """A call authenticated as the App. Returns the response; the caller reads its status."""
        response = self._send(method, path, self.app_jwt(), raise_on_trouble=False)
        self._raise_for_trouble(response)
        return response

    # ---- installation tokens

    @timing.timed("github_token")
    def installation_token(self, installation_id: int) -> str:
        """A token for the installation: cached until 5 minutes before it expires."""
        with self._token_lock:
            cached = self._tokens.get(installation_id)
            if cached and cached[1] - TOKEN_REFRESH_MARGIN > now():
                return cached[0]
            return self._fetch_token(installation_id)

    def _fetch_token(self, installation_id: int) -> str:
        """Ask GitHub for a new token. Call with the token lock held."""
        response = self._as_app("POST", f"/app/installations/{int(installation_id)}/access_tokens")
        if response.status_code != 201:
            logger.warning("github installation token status=%s", response.status_code)
            raise GitHubUnavailable(
                f"GitHub refused the installation token ({response.status_code})"
            )
        data = self._json(response)
        try:
            token = data["token"]
            expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise GitHubUnavailable(
                "GitHub sent an installation token in an unexpected shape"
            ) from None
        if not isinstance(token, str) or not token:
            raise GitHubUnavailable("GitHub sent an installation token in an unexpected shape")
        previous = self._tokens.get(installation_id)
        if previous:
            self._retired[previous[0]] = installation_id
            while len(self._retired) > RETIRED_TOKENS:
                self._retired.popitem(last=False)
        self._tokens[installation_id] = (token, expires)
        return token

    def renew(self, token: str) -> str | None:
        """A fresh token to replace `token`, which GitHub just refused with a 401. None if this
        App did not issue it. A token another thread already replaced is answered with that
        thread's replacement, so a burst of 401s asks GitHub once."""
        with self._token_lock:
            for installation_id, (current, _) in self._tokens.items():
                if current == token:
                    return self._fetch_token(installation_id)
            installation_id = self._retired.get(token)
            if installation_id is not None and installation_id in self._tokens:
                return self._tokens[installation_id][0]
        return None

    # ---- which installation is where: read from the database, which housekeeping keeps

    def installation_for_repo(self, full_name: str) -> int | None:
        """The App's installation on the repository, or None, as the last housekeeping run
        found it (housekeeping.state). Raises NotFound for a name that is not a repository name."""
        from housekeeping import state

        owner, repo = split_repo(full_name)
        return state.installation_for_repo(self.creds.name, f"{owner}/{repo}")

    def installation_for_org(self, org: str) -> int | None:
        from housekeeping import state

        return state.installation_for_account(self.creds.name, valid_name(org))

    def token_for_repo(self, full_name: str) -> str | None:
        """A token of the installation on this repository, or None where there is none."""
        installation = self.installation_for_repo(full_name)
        return self.installation_token(installation) if installation else None

    def token_for_org(self, org: str) -> str | None:
        installation = self.installation_for_org(org)
        return self.installation_token(installation) if installation else None

    def home_token(self) -> str | None:
        """A token of the connection's fixed installation, if it has one."""
        installation = self.creds.installation_id
        return self.installation_token(installation) if installation else None

    def home_reads_public(self) -> bool:
        """Whether the home installation's token reads public repositories it is not installed
        on, as the last housekeeping run found (plan 7.1, "Verify first"). False until a run has
        found it does."""
        from housekeeping import state

        return bool(self.creds.installation_id) and state.home_reads_public(self.creds.name)

    # ---- what housekeeping asks GitHub (nothing else calls these)

    def list_installations(self) -> list[dict[str, Any]]:
        """Every installation of the App: {"id", "account", "account_type", "selection"}, and for
        an installation on selected repositories, "repositories" (lower-cased "owner/name").
        Raises GitHubUnavailable unless GitHub answered every page."""
        found = []
        for item in self._pages_as_app("/app/installations"):
            account = item.get("account") if isinstance(item, dict) else None
            installation_id = item.get("id") if isinstance(item, dict) else None
            login = account.get("login") if isinstance(account, dict) else None
            selection = item.get("repository_selection")
            if (
                isinstance(installation_id, bool)
                or not isinstance(installation_id, int)
                or not isinstance(login, str)
                or selection not in ("all", "selected")
            ):
                raise GitHubUnavailable("GitHub sent an installation in an unexpected shape")
            entry = {
                "id": installation_id,
                "account": login,
                "account_type": account.get("type") or "",
                "selection": selection,
                "repositories": [],
            }
            if selection == "selected":
                entry["repositories"] = self._installation_repositories(installation_id)
            found.append(entry)
        return found

    def _pages_as_app(self, path: str) -> list[Any]:
        items: list[Any] = []
        for page in range(1, MAX_PAGES + 1):
            response = self._as_app("GET", f"{path}?per_page={PAGE_SIZE}&page={page}")
            if response.status_code != 200:
                raise GitHubUnavailable(f"GitHub answered {response.status_code}")
            data = self._json(response)
            if not isinstance(data, list):
                raise GitHubUnavailable("GitHub sent a list in an unexpected shape")
            items.extend(data)
            if len(data) < PAGE_SIZE:
                return items
        raise GitHubUnavailable("GitHub sent more pages than expected")

    def _installation_repositories(self, installation_id: int) -> list[str]:
        return sorted(self.installation_privacy(installation_id))

    def installation_privacy(self, installation_id: int) -> dict[str, bool]:
        """Every repository the installation covers (lower-cased "owner/name") and whether GitHub
        says it is private. Raises GitHubUnavailable unless GitHub answered every page in the
        shape expected: a repository whose privacy is not said is not left out but counted
        private, so nothing is ever taken for public that GitHub did not call public."""
        token = self.installation_token(installation_id)
        found: dict[str, bool] = {}
        for page in range(1, MAX_PAGES + 1):
            response = self._send(
                "GET", f"/installation/repositories?per_page={PAGE_SIZE}&page={page}", token
            )
            if response.status_code != 200:
                raise GitHubUnavailable(f"GitHub answered {response.status_code}")
            data = self._json(response)
            repos = data.get("repositories") if isinstance(data, dict) else None
            if not isinstance(repos, list):
                raise GitHubUnavailable("GitHub sent repositories in an unexpected shape")
            for repo in repos:
                name = repo.get("full_name") if isinstance(repo, dict) else None
                if isinstance(name, str):
                    found[name.lower()] = repo.get("private") is not False
            if len(repos) < PAGE_SIZE:
                return found
        raise GitHubUnavailable("GitHub sent more pages than expected")

    def probe_home_reads_public(self, full_name: str) -> bool:
        """Whether the home installation's token reads `full_name`, a public repository the App
        is not installed on: GitHub answers 200 and says it is public. Raises GitHubUnavailable
        when GitHub could not be asked."""
        owner, repo = split_repo(full_name)
        token = self.home_token()
        if not token:
            return False
        response = self._send("GET", f"/repos/{owner}/{repo}", token, raise_on_trouble=False)
        self._raise_for_trouble(response)
        if response.status_code != 200:
            return False
        data = self._json(response)
        return isinstance(data, dict) and data.get("private") is False


# ---------------------------------------------------------------- the clients, by connection

_apps: dict[str, GitHubApp] = {}
_apps_lock = threading.Lock()


def app_for(name: str) -> GitHubApp:
    """The client for the connection called `name`, made once and kept (made again if its
    credentials in the environment have changed). Raises ImproperlyConfigured."""
    creds = credentials(name)
    with _apps_lock:
        app = _apps.get(name)
        if app is None or app.creds != creds:
            app = _apps[name] = GitHubApp(creds)
        return app


def default_app() -> GitHubApp:
    """The default connection's client (App A)."""
    from registry import get_registry

    return app_for(get_registry().default_connection.name)


def renew_token(token: str) -> str | None:
    """Replace an installation token GitHub refused, once. None when it is not one of ours."""
    with _apps_lock:
        apps = list(_apps.values())
    for app in apps:
        fresh = app.renew(token)
        if fresh:
            return fresh
    return None


def reset() -> None:
    """Forget every client and the tokens they hold. For tests, which clear Django's cache (the
    lookups) as well."""
    with _apps_lock:
        _apps.clear()
    with _sound_keys_lock:
        _sound_keys.clear()
