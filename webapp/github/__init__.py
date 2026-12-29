"""GitHub, behind one interface (see gateway.py).

`get_gateway()` is the only way the rest of the app reaches GitHub. Offline local mode uses
invented fixtures with no network; live-read local mode reads the real API with a personal
token (the GitHub CLI's session or GITHUB_TOKEN: personal.py). With GITHUB_TOKEN it keeps the
invented local people; with the CLI's session the person is the CLI's account, so GitHub says
what they may do (personal.signs_in_as_gh) and the gateway is the live one alone. Everywhere
else (a deployment, and the real-sign-in local mode) the gateway is the live one reading
through the default connection's GitHub App.
"""

from pathlib import Path

from django.conf import settings

from osaid_review.localmode import LIVE_READ, OFFLINE

from . import personal
from .gateway import (
    CannotCheck,
    Gateway,
    GitHubError,
    GitHubUnavailable,
    NotFound,
    PullInfo,
    PullPage,
    RepoInfo,
)

__all__ = [
    "CannotCheck",
    "Gateway",
    "GitHubError",
    "GitHubUnavailable",
    "NotFound",
    "PullInfo",
    "PullPage",
    "RepoInfo",
    "get_gateway",
    "set_gateway",
]

_override: Gateway | None = None
_local: dict[tuple, Gateway] = {}


def set_gateway(gateway: Gateway | None) -> Gateway | None:
    """Replace the gateway (None: back to the one the settings call for). Returns the one it
    replaced. For tests; see github.testing."""
    global _override
    previous, _override = _override, gateway
    return previous


def _fixture_gateway() -> Gateway:
    from accounts.local_users import load_local_users

    from .fixtures import FixtureGateway, Identity

    key = (
        Path(settings.GITHUB_FIXTURES_FILE),
        Path(settings.LOCAL_USERS_FILE),
        Path(settings.GITHUB_PULL_FIXTURES_FILE),
        settings.GITHUB_DEMO_FIXTURES_FILE,
    )
    if key not in _local:
        identities = {
            user.login: Identity(teams=set(user.teams), permissions=dict(user.permissions))
            for user in load_local_users()
        }
        _local[key] = FixtureGateway.from_path(
            key[0], identities, pulls_path=key[2], demo_path=key[3]
        )
    return _local[key]


class CompositeGateway:
    """Data from one gateway, who people are from another. In live-read local mode the
    signed-in user is invented, so GitHub cannot say what they may do: the fixtures do."""

    def __init__(self, data: Gateway, identity: Gateway) -> None:
        self._data, self._identity = data, identity

    def get_repo(self, full_name):
        return self._data.get_repo(full_name)

    def read_file(self, full_name, path, ref):
        return self._data.read_file(full_name, path, ref)

    def list_open_pulls(self, full_name, etag):
        return self._data.list_open_pulls(full_name, etag)

    def get_pull(self, full_name, number):
        return self._data.get_pull(full_name, number)

    def list_owner_repos(self, owner):
        return self._data.list_owner_repos(owner)

    def user_forks(self, login, user_token):
        return self._data.user_forks(login, user_token)

    def token_login(self):
        """The account the personal token belongs to (asked of the live gateway), if it can say."""
        lookup = getattr(self._data, "token_login", None)
        return lookup() if lookup is not None else None

    def team_membership(self, org, team_slug, login):
        return self._identity.team_membership(org, team_slug, login)

    # ---- the pull request reads: all data

    def get_pull_detail(self, full_name, number):
        return self._data.get_pull_detail(full_name, number)

    def pull_timeline(self, full_name, number):
        return self._data.pull_timeline(full_name, number)

    def pull_commits(self, full_name, number):
        return self._data.pull_commits(full_name, number)

    def pull_files(self, full_name, number):
        return self._data.pull_files(full_name, number)

    def commit_diff(self, full_name, sha):
        return self._data.commit_diff(full_name, sha)

    def compare_files(self, full_name, base_sha, head_sha):
        return self._data.compare_files(full_name, base_sha, head_sha)

    def review_threads(self, full_name, number):
        return self._data.review_threads(full_name, number)

    def commit_checks(self, full_name, sha):
        return self._data.commit_checks(full_name, sha)

    def check_annotations(self, full_name, check_id):
        return self._data.check_annotations(full_name, check_id)

    def job_steps(self, full_name, job_id):
        return self._data.job_steps(full_name, job_id)

    def job_log(self, full_name, job_id):
        return self._data.job_log(full_name, job_id)

    def row_facts(self, full_name, count=None):
        return self._data.row_facts(full_name, count)

    def fetch_media(self, url, byte_range=None):
        return self._data.fetch_media(url, byte_range)

    def download_tarball(self, full_name, sha, max_bytes, out):
        return self._data.download_tarball(full_name, sha, max_bytes, out)

    def repo_permission(self, full_name, login, user_token):
        return self._identity.repo_permission(full_name, login, user_token)

    def answers_permission(self, full_name):
        return self._identity.answers_permission(full_name)

    def visibility(self, full_name):
        return self._data.visibility(full_name)


_live: Gateway | None = None


def _live_gateway() -> Gateway:
    global _live
    if _live is None:
        from .live import LiveGateway

        _live = LiveGateway()
    return _live


def get_gateway() -> Gateway:
    if _override is not None:
        return _override
    if settings.LOCAL_MODE == OFFLINE:
        return _fixture_gateway()
    if settings.LOCAL_MODE == LIVE_READ:
        if personal.signs_in_as_gh():
            return _live_gateway()  # a real person: GitHub says what they may do
        return CompositeGateway(_live_gateway(), _fixture_gateway())
    return _live_gateway()
