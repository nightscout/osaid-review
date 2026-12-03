"""The cache: CACHES from CACHE_URL, what goes in it (facts from GitHub, never a token), its keys,
and a cache server that fails, which must cost misses and never a page. No network: canned HTTP
(`responses`) and the invented fixtures only."""

import json
import logging
import os
import pickle
import re
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest
import responses
from django.core.cache import cache
from django.core.cache.backends.base import BaseCache
from django.core.exceptions import ImproperlyConfigured

from github import apps
from github.live import LiveGateway
from osaid_review import cacheconfig, caching
from osaid_review.cacheconfig import LOCMEM, REDIS, caches_from_url
from osaid_review.localmode import LIVE_READ
from pulls.models import PullRequest, Repository
from pulls.prdata import PullData
from tests.apps_helpers import API, START, Clock, claims, configure, token_body
from tests.pulls_helpers import Spy, hand_gateway

WEBAPP = Path(__file__).resolve().parent.parent
REPO, NUMBER = "nightscout/Trio", 9001
PR_PAGE = f"/pr/{REPO}/{NUMBER}/"
SAFE_KEY = re.compile(r"[a-z][a-z0-9-]*:[0-9a-f]{64}")

HOME_TOKEN = "ghs_HOMEINSTALLATIONTOKEN0001"
REPO_TOKEN = "ghs_REPOINSTALLATIONTOKEN0002"
PERSONAL_TOKEN = "ghp_PERSONALTOKENFORTESTS0003"
USER_TOKEN = "ghu_PERSONSOWNUSERTOKEN0004"


class BrokenCache(BaseCache):
    """A cache server that is down: every call raises, as Django's RedisCache does then."""

    calls = 0

    def __init__(self, location, params):
        super().__init__(params)

    def _down(self, *args, **kwargs):
        BrokenCache.calls += 1
        raise ConnectionError("the cache server is down")

    get = set = add = delete = touch = has_key = incr = clear = _down
    get_many = set_many = delete_many = _down


@pytest.fixture
def broken_cache(settings, monkeypatch):
    settings.CACHES = {"default": {"BACKEND": f"{__name__}.BrokenCache"}}
    # Restored afterwards, so the pause after a failure does not reach the next test
    monkeypatch.setattr(caching, "_last_warning", float("-inf"))
    monkeypatch.setattr(caching, "_paused_until", float("-inf"))
    monkeypatch.setattr(BrokenCache, "calls", 0)
    with pytest.raises(ConnectionError):
        cache.get("anything")  # the broken one is in place
    BrokenCache.calls = 0
    return settings


@pytest.fixture
def mocked():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock_:
        yield mock_


@pytest.fixture
def app_mode(monkeypatch, settings):
    """Reads through App A (connection "nightscout", id 1001, home installation 99)."""
    settings.LOCAL_MODE = None
    settings.GITHUB_READ_TOKEN = ""
    monkeypatch.setattr(apps, "now", Clock())
    configure(monkeypatch, "nightscout", app_id="1001", installation="99")


def install_token(mocked, installation, token):
    mocked.post(
        f"{API}/app/installations/{installation}/access_tokens",
        json=token_body(token, START + 3600),
        status=201,
    )


def lookup(mocked, repo, installation=None):
    url = f"{API}/repos/{repo}/installation"
    if installation is None:
        mocked.get(url, status=404, json={"message": "Not Found"})
    else:
        mocked.get(url, json={"id": installation})


def stored() -> dict[str, bytes]:
    """Everything in the (in-memory) cache: its keys and pickled values."""
    return dict(cache._cache)


# ---------------------------------------------------------------- CACHES from CACHE_URL


def test_unset_is_this_processs_memory_with_room_for_thousands_of_entries():
    config = caches_from_url("")["default"]
    assert config["BACKEND"] == LOCMEM
    assert config["OPTIONS"]["MAX_ENTRIES"] == 5000
    assert config["KEY_PREFIX"] == "osaid-review"
    assert config["VERSION"] == cacheconfig.VERSION


def test_a_redis_url_is_djangos_own_redis_cache_with_short_timeouts():
    config = caches_from_url("redis://cache.internal:6379/0", key_prefix="staging")["default"]
    assert config["BACKEND"] == REDIS == "django.core.cache.backends.redis.RedisCache"
    assert config["LOCATION"] == "redis://cache.internal:6379/0"
    assert config["OPTIONS"] == {"socket_connect_timeout": 1, "socket_timeout": 1}
    assert config["KEY_PREFIX"] == "staging"


def test_a_redis_urls_own_options_win_and_tls_is_kept():
    config = caches_from_url("rediss://:not-a-real-password@cache.internal:6380/1?socket_timeout=3")
    config = config["default"]
    assert config["BACKEND"] == REDIS
    assert config["LOCATION"] == "rediss://:not-a-real-password@cache.internal:6380/1"
    assert config["OPTIONS"] == {"socket_timeout": 3, "socket_connect_timeout": 1}


def test_redis_means_djangos_backend_even_if_django_redis_is_installed(monkeypatch):
    monkeypatch.setitem(
        cacheconfig.environ.Env.CACHE_SCHEMES, "redis", "django_redis.cache.RedisCache"
    )
    assert caches_from_url("redis://cache.internal:6379/0")["default"]["BACKEND"] == REDIS


def test_a_locmem_url_gets_the_larger_default_unless_it_says_otherwise():
    assert caches_from_url("locmemcache://")["default"]["OPTIONS"]["MAX_ENTRIES"] == 5000
    config = caches_from_url("locmemcache://?max_entries=50")["default"]
    assert config["OPTIONS"]["MAX_ENTRIES"] == 50


def test_a_dbcache_url_is_a_table_with_room_for_every_processs_reads():
    config = caches_from_url("dbcache://osaid_review_cache")["default"]
    assert config["BACKEND"] == "django.core.cache.backends.db.DatabaseCache"
    assert config["LOCATION"] == "osaid_review_cache"
    assert config["OPTIONS"]["MAX_ENTRIES"] == 20000
    config = caches_from_url("dbcache://osaid_review_cache?max_entries=50")["default"]
    assert config["OPTIONS"]["MAX_ENTRIES"] == 50


def test_the_version_is_the_codes_whatever_the_url_says():
    config = caches_from_url("redis://cache.internal:6379/0?version=7")["default"]
    assert config["VERSION"] == cacheconfig.VERSION


@pytest.mark.parametrize("url", ["nosuchcache://x", "http://cache.internal/"])
def test_an_unknown_scheme_is_a_configuration_error(url):
    with pytest.raises(ImproperlyConfigured):
        caches_from_url(url)


@pytest.mark.parametrize("prefix", ["has space", "new\nline", "x" * 65, "a:b"])
def test_a_key_prefix_that_would_make_unsafe_keys_is_refused(prefix):
    with pytest.raises(ImproperlyConfigured, match="CACHE_KEY_PREFIX"):
        caches_from_url("", key_prefix=prefix)


def test_the_tests_use_the_default_in_memory_cache(settings):
    assert settings.CACHES["default"]["BACKEND"] == LOCMEM
    assert settings.CACHES["default"]["KEY_PREFIX"] == "osaid-review-tests"


def _settings_caches(**env: str) -> dict:
    """CACHES as settings.py makes them from this environment, in a fresh interpreter. Nothing
    connects: reading the setting does not open the cache."""
    environment = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "osaid_review.settings",
        "SECRET_KEY": "test-only-not-a-secret",
        **env,
    }
    script = "import json; from django.conf import settings; print(json.dumps(settings.CACHES))"
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=WEBAPP,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(done.stdout)["default"]


def test_settings_read_cache_url_and_the_key_prefix():
    config = _settings_caches(CACHE_URL="redis://cache.internal:6379/2", CACHE_KEY_PREFIX="prod")
    assert config["BACKEND"] == REDIS
    assert config["LOCATION"] == "redis://cache.internal:6379/2"
    assert config["KEY_PREFIX"] == "prod"


def test_settings_without_cache_url_use_memory():
    config = _settings_caches(CACHE_URL="", CACHE_KEY_PREFIX="osaid-review")
    assert config["BACKEND"] == LOCMEM
    assert config["OPTIONS"]["MAX_ENTRIES"] == 5000


# ---------------------------------------------------------------- the App's lookups are shared


def test_installation_lookups_are_kept_in_djangos_cache_for_every_process(
    app_mode, mocked, monkeypatch
):
    lookup(mocked, REPO, 7)
    lookup(mocked, "loopandlearn/LoopKit")
    assert apps.default_app().installation_for_repo(REPO) == 7
    assert apps.default_app().installation_for_repo("loopandlearn/LoopKit") is None
    assert len(mocked.calls) == 2
    name = caching.key("github-app-lookup", "1001", "repo:nightscout/trio")
    assert cache.get(name) == (7, START + apps.LOOKUP_SECONDS)

    apps.reset()  # another process: no client, no tokens, but the same cache
    assert apps.default_app().installation_for_repo(REPO) == 7
    assert apps.default_app().installation_for_repo("loopandlearn/LoopKit") is None
    assert len(mocked.calls) == 2


def test_the_public_answer_is_shared_but_each_process_gets_its_own_token(app_mode, mocked):
    lookup(mocked, "loopandlearn/LoopKit")
    install_token(mocked, 99, HOME_TOKEN)
    mocked.get(f"{API}/repos/loopandlearn/LoopKit", json={"private": False})
    gw = LiveGateway()
    assert gw.token_for("loopandlearn/LoopKit") == HOME_TOKEN
    asked = [c.request.url for c in mocked.calls]
    assert len(asked) == 3  # the lookup, the home token, the probe

    apps.reset()
    assert LiveGateway().token_for("loopandlearn/LoopKit") == HOME_TOKEN
    again = [c.request.url for c in mocked.calls][3:]
    assert again == [f"{API}/app/installations/99/access_tokens"]  # only the token


def test_another_app_does_not_take_this_apps_answers(app_mode, mocked, monkeypatch):
    configure(monkeypatch, "trio-harness", app_id="2002", installation="55")
    lookup(mocked, REPO, 7)
    lookup(mocked, REPO, 8)
    assert apps.app_for("nightscout").installation_for_repo(REPO) == 7
    assert apps.app_for("trio-harness").installation_for_repo(REPO) == 8
    issuers = [claims(c.request.headers["Authorization"])["iss"] for c in mocked.calls]
    assert issuers == ["1001", "2002"]


# ---------------------------------------------------------------- never a token


def test_no_token_or_jwt_is_ever_written_to_the_cache(app_mode, mocked, settings):
    lookup(mocked, REPO, 7)
    lookup(mocked, "loopandlearn/LoopKit")
    install_token(mocked, 7, REPO_TOKEN)
    install_token(mocked, 99, HOME_TOKEN)
    mocked.get(f"{API}/repos/loopandlearn/LoopKit", json={"private": False, "permissions": {}})
    commits = f"/repos/{REPO}/pulls/{NUMBER}/commits"
    mocked.get(f"{API}{commits}", json=[{"sha": "a" * 40}], headers={"ETag": 'W/"c1"'})
    gw = LiveGateway()

    assert gw.token_for(REPO) == REPO_TOKEN
    assert gw.token_for("loopandlearn/LoopKit") == HOME_TOKEN
    gw._fetch(commits, gw._read_token(REPO), "commits")  # a reply, kept with its ETag
    assert gw.repo_permission("loopandlearn/LoopKit", "someone", USER_TOKEN) == "none"
    settings.LOCAL_MODE = LIVE_READ  # the personal token's mode
    settings.GITHUB_TOKEN = PERSONAL_TOKEN
    gw._fetch(commits, gw.token_for(""), "commits")

    jwts = [
        c.request.headers["Authorization"].removeprefix("Bearer ")
        for c in mocked.calls
        if c.request.url.endswith("/installation")
    ]
    secrets = [HOME_TOKEN, REPO_TOKEN, PERSONAL_TOKEN, USER_TOKEN, *jwts]
    kept = stored()
    prefixes = {k.split(":")[2] for k in kept}  # KEY_PREFIX:VERSION:key
    assert {"github-app-lookup", "github-etag"} <= prefixes  # the check below is not vacuous
    for name, blob in kept.items():
        value = repr(pickle.loads(blob))  # noqa: S301 - what this test itself stored
        for secret in secrets:
            assert secret not in name
            assert secret.encode() not in blob
            assert secret not in value


# ---------------------------------------------------------------- keys


def test_a_key_is_a_fixed_prefix_and_a_hash_however_long_or_odd_the_parts():
    odd = ("/repos/a/b/contents/" + "x" * 5000, "q= a\nb\x00", "ünïcode", None, 7, ("t",))
    made = caching.key("github-etag", *odd)
    assert SAFE_KEY.fullmatch(made) and len(made) == len("github-etag:") + 64
    assert caching.key("github-etag", *odd) == made
    assert caching.key("github-etag", *odd[:-1]) != made


@pytest.mark.parametrize("prefix", ["", "Upper", "has space", "a:b", "x" * 41, "1st"])
def test_a_key_prefix_must_be_a_short_lower_case_word(prefix):
    with pytest.raises(ValueError):
        caching.key(prefix, "x")


def test_every_key_the_app_stores_is_bounded_and_safe(app_mode, mocked, settings, use_gateway):
    long_repo = "nightscout/" + "r" * 90
    lookup(mocked, long_repo, 7)
    install_token(mocked, 7, REPO_TOKEN)
    path = f"/repos/{long_repo}/contents/" + "/".join(["deep"] * 60)
    mocked.get(f"{API}{path}", json={"ok": True}, headers={"ETag": 'W/"e"'})
    with mock.patch.object(caching, "set", wraps=caching.set) as wrote:
        gw = LiveGateway()
        gw._fetch(path, gw._read_token(long_repo), "a file", params={"ref": "a b&c=d"})
        spy = use_gateway(Spy(hand_gateway()))
        info = spy.inner.get_pull(REPO, NUMBER)
        PullData(
            PullRequest(
                repository=Repository(full_name=REPO), number=NUMBER, head_sha=info.head_sha
            ),
            spy,
        ).timeline()
    names = [c.args[0] for c in wrote.call_args_list]
    assert {n.split(":")[0] for n in names} == {"github-app-lookup", "github-etag", "pulldata"}
    assert all(SAFE_KEY.fullmatch(n) for n in names), names
    assert all(len(k) < 120 and not re.search(r"\s", k) for k in stored())


# ---------------------------------------------------------------- what is stored must pickle


def test_a_value_that_will_not_pickle_is_skipped_not_an_error(monkeypatch):
    monkeypatch.setattr(caching, "_paused_until", float("-inf"))
    caching.set("pulldata:x", threading.Lock(), 60)
    assert caching.get("pulldata:x", "missing") == "missing"
    caching.set("pulldata:y", "fine", 60)  # a bad value is not a bad server: no pause
    assert caching.get("pulldata:y") == "fine"


def test_every_read_of_the_pull_request_page_is_kept_whole(settings, use_gateway, monkeypatch):
    settings.LOCAL_MODE = None  # the real (caching) behaviour

    def fail(what, exc):
        raise AssertionError(f"the cache could not {what}: {exc!r}")

    monkeypatch.setattr(caching, "_failed", fail)
    spy = use_gateway(Spy(hand_gateway()))
    pr = PullRequest(
        repository=Repository(full_name=REPO),
        number=NUMBER,
        head_sha=spy.inner.get_pull(REPO, NUMBER).head_sha,
    )

    def read_everything(data):
        detail = data.detail()
        reads = [detail, data.timeline(), data.threads(), data.commits(), data.files()]
        checks = data.head_checks()
        reads += [checks, data.commit_diff(pr.head_sha)]
        for run in checks.runs if checks else ():
            reads.append(data.annotations(run.id))
            if run.is_actions:
                reads += [data.steps(run.id), data.job_log(run.id)]
        return reads

    first = read_everything(PullData(pr, spy))
    assert first[0] is not None and first[5] is not None and first[5].runs
    asked = len(spy.calls)
    second = read_everything(PullData(pr, spy))
    assert second == first
    # Everything came from the cache, except perhaps what GitHub said was not there (not kept)
    assert len(spy.calls) - asked <= sum(1 for value in first if value is None)


# ---------------------------------------------------------------- a cache that is down


def test_a_broken_cache_is_a_miss_and_is_logged_without_values(broken_cache, caplog):
    with caplog.at_level(logging.WARNING, logger="osaid_review.caching"):
        assert caching.get("pulldata:x") is None
        assert caching.get("pulldata:x", "default") == "default"
        caching.set("pulldata:x", {"secret-looking": "value"}, 60)
        caching.delete("pulldata:x")
    assert len(caplog.records) == 1  # once a minute at most
    assert "ConnectionError" in caplog.text and "value" not in caplog.text


def test_after_the_server_fails_the_cache_is_left_alone_for_a_while(broken_cache, monkeypatch):
    for _ in range(5):
        assert caching.get("pulldata:x", "miss") == "miss"
        caching.set("pulldata:x", 1, 60)
    assert BrokenCache.calls == 1  # one timeout, not ten
    monkeypatch.setattr(caching, "_paused_until", float("-inf"))  # the pause is over
    caching.get("pulldata:x")
    assert BrokenCache.calls == 2


def test_github_reads_work_with_a_broken_cache(broken_cache, app_mode, mocked):
    lookup(mocked, REPO, 7)
    lookup(mocked, REPO, 7)
    assert apps.default_app().installation_for_repo(REPO) == 7
    assert apps.default_app().installation_for_repo(REPO) == 7  # asked again: nothing was kept
    assert len(mocked.calls) == 2

    install_token(mocked, 7, REPO_TOKEN)
    commits = f"/repos/{REPO}/pulls/{NUMBER}/commits"
    mocked.get(f"{API}{commits}", json=[{"sha": "a" * 40}], headers={"ETag": 'W/"c1"'})
    gw = LiveGateway()
    for _ in range(2):
        data, _following = gw._fetch(commits, gw._read_token(REPO), "commits")
        assert data == [{"sha": "a" * 40}]
    sent = [c.request for c in mocked.calls if c.request.url.endswith("/commits")]
    assert len(sent) == 2 and not any("If-None-Match" in r.headers for r in sent)


def test_pull_request_reads_work_with_a_broken_cache(broken_cache, use_gateway):
    broken_cache.LOCAL_MODE = None  # the caching behaviour
    spy = use_gateway(Spy(hand_gateway()))
    pr = PullRequest(
        repository=Repository(full_name=REPO),
        number=NUMBER,
        head_sha=spy.inner.get_pull(REPO, NUMBER).head_sha,
    )
    first = PullData(pr, spy)
    assert first.timeline() is not None and first.unavailable is False
    assert PullData(pr, spy).timeline() == first.timeline()
    assert spy.count("pull_timeline") == 2


def test_pages_still_load_with_a_broken_cache(broken_cache, local_client):
    for path in ("/", PR_PAGE, f"{PR_PAGE}commits/", f"{PR_PAGE}checks/"):
        response = local_client.get(path)
        assert response.status_code == 200, path


# ---------------------------------------------------------------- one way in


def test_only_osaid_review_caching_talks_to_djangos_cache():
    """Everything goes through osaid_review.caching, so every use has its error handling."""
    imports = re.compile(r"^\s*(from|import) django\.core(\.cache\b| import cache\b)", re.MULTILINE)
    folders = ("osaid_review", "accounts", "github", "pulls", "runs", "registry", "drivers")
    hits = []
    for folder in (*folders, "adapters"):
        for path in sorted((WEBAPP / folder).rglob("*.py")):
            if path.relative_to(WEBAPP).as_posix() == "osaid_review/caching.py":
                continue
            if imports.search(path.read_text(encoding="utf-8")):
                hits.append(path.relative_to(WEBAPP).as_posix())
    assert not hits, f"use osaid_review.caching instead in: {hits}"
