"""The canonical log line: one per request, as key=value, with where its time went (queries, new
connections, GitHub calls and the wait to send them, the steps of the app), including what a pool
thread does for it; never a query string; nothing for /healthz and /static/. And the two decorators
that time a step and a call to GitHub."""

import json
import logging
import re
import threading
import time

import pytest
import requests
import responses
from django.conf import settings
from django.contrib.auth import get_user_model
from prometheus_client import REGISTRY

from github.client import GitHubClient, _in_flight
from github.gateway import GitHubUnavailable
from osaid_review import timing

PAIR = re.compile(r'([\w-]+)=("(?:[^"\\]|\\.)*"|[^\s"]*)')


def pairs(text: str) -> dict[str, str]:
    """The key=value pairs of a line, unquoted. Fails when anything else is on it."""
    kind, _, rest = text.partition(" ")
    assert kind in ("canonical-log-line", "github-request")
    assert PAIR.sub("", rest).strip() == ""
    return {k: json.loads(v) if v.startswith('"') else v for k, v in PAIR.findall(rest)}


def lines(caplog, logger: str = "osaid_review.timing") -> list[dict[str, str]]:
    return [pairs(r.getMessage()) for r in caplog.records if r.name == logger]


def timing_lines(caplog) -> list[dict[str, str]]:
    return lines(caplog)


def steps_timed(step: str) -> float:
    return REGISTRY.get_sample_value("osaid_step_duration_seconds_count", {"step": step}) or 0.0


# ---------------------------------------------------------------- the line


def test_a_request_is_one_line_with_its_path_and_never_its_query(client, db, caplog):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        response = client.get("/accounts/login/?next=/secret-signed-address")
    [line] = timing_lines(caplog)
    assert (line["work"], line["method"], line["status"]) == ("request", "GET", "200")
    assert (line["path"], line["route"]) == ("/accounts/login/", "accounts/login/")
    assert re.fullmatch(r"[0-9a-f]{16}", line["request_id"])
    assert int(line["duration_ms"]) >= 0 and int(line["cpu_ms"]) >= 0
    assert int(line["worker_active"]) == 1 and int(line["worker_served"]) >= 1
    assert "secret-signed-address" not in caplog.text
    assert response.status_code == 200


def test_a_path_cannot_forge_a_key_or_a_line(client, db, caplog):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        client.get("/no%20status=200%0Acanonical-log-line%20status=200%22")
    [line] = timing_lines(caplog)  # one record, and every pair on it is one of ours
    assert line["path"] == '/no status=200\ncanonical-log-line status=200"'
    assert line["status"] != "200"
    assert "\n" not in caplog.records[-1].getMessage()


@pytest.mark.parametrize("path", ["/healthz", "/static/app.css"])
def test_the_probe_and_static_files_are_not_logged(client, caplog, path):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        client.get(path)
    assert timing_lines(caplog) == []


@pytest.mark.django_db
def test_a_page_says_which_steps_it_took(local_client, caplog):
    before = steps_timed("template")
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        assert local_client.get("/all/").status_code == 200
    [line] = timing_lines(caplog)
    assert line["view"] == "pulls_all"
    assert int(line["step_template_ms"]) > 0
    assert int(line["db_queries"]) > 0
    assert re.fullmatch(r"[A-Z]+( \w+)?", line["db_slowest"])
    assert steps_timed("template") > before


@pytest.mark.django_db
def test_a_query_is_named_by_its_verb_and_table_never_its_values(caplog):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"), timing.work("test"):
        get_user_model().objects.filter(username="a-person").first()
    [line] = timing_lines(caplog)
    assert line["db_queries"] == "1"
    assert line["db_slowest"] == "SELECT auth_user"
    assert "a-person" not in caplog.text


@pytest.mark.django_db
def test_database_queries_count_towards_the_request_they_run_for():
    stats = timing.Stats()
    with timing.attached(stats):
        get_user_model().objects.count()
        get_user_model().objects.exists()
    assert stats.db_queries == 2
    get_user_model().objects.count()  # outside any request: counted nowhere
    assert stats.db_queries == 2


def test_work_outside_a_request_writes_its_line_even_when_it_fails(caplog):
    with (
        caplog.at_level(logging.INFO, logger="osaid_review.timing"),
        pytest.raises(ValueError),
        timing.work("pulls_sync") as stats,
    ):
        stats.note(outcome="failed", repositories=3)
        raise ValueError
    [line] = timing_lines(caplog)
    assert (line["work"], line["outcome"], line["repositories"]) == ("pulls_sync", "failed", "3")


def test_a_note_goes_on_the_line_and_only_inside_a_request(caplog):
    timing.note(mcp="outside")  # nothing to note it on: no error, nothing kept
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"), timing.work("test"):
        timing.note(mcp="tools/call whoami")
    [line] = timing_lines(caplog)
    assert line["mcp"] == "tools/call whoami"


def test_every_line_logged_for_a_request_ends_with_its_id():
    config = settings.LOGGING
    assert config["handlers"]["console"]["filters"] == ["work_tag"]
    formatter = logging.Formatter(config["formatters"]["plain"]["format"])

    def printed() -> str:
        record = logging.makeLogRecord({"msg": "hello", "name": "x", "levelname": "INFO"})
        assert timing.WorkTag().filter(record)
        return formatter.format(record)

    assert printed().endswith("x: hello")
    with timing.work("test") as stats:
        assert printed().endswith(f"x: hello request_id={stats.request_id}")


# ---------------------------------------------------------------- steps


def test_a_step_is_timed_each_time_with_the_steps_inside_it(caplog):
    @timing.timed("test_inner")
    def inner():
        time.sleep(0.005)

    @timing.timed("test_outer")
    def outer(again: bool = True) -> str:
        """Kept."""
        inner()
        inner()
        return outer(False) if again else "done"

    before = steps_timed("test_outer")
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"), timing.work("test"):
        assert outer() == "done"
    [line] = timing_lines(caplog)
    assert line["step_test_inner_n"] == "4"
    assert "step_test_outer_n" not in line  # itself inside itself is one time, not two
    assert int(line["step_test_outer_ms"]) >= int(line["step_test_inner_ms"]) >= 19
    assert list(line).index("step_test_outer_ms") < list(line).index("step_test_inner_ms")
    assert steps_timed("test_outer") == before + 1
    assert outer.__doc__ == "Kept."


def test_a_step_that_raises_is_timed_and_raises():
    @timing.timed(lambda what: f"test_{what}")
    def broken(what):
        raise KeyError(what)

    before = steps_timed("test_named")
    with pytest.raises(KeyError):
        broken("named")
    assert steps_timed("test_named") == before + 1


# ---------------------------------------------------------------- GitHub


@responses.activate
def test_every_github_call_is_counted_and_logged(caplog):
    responses.get("https://api.github.com/repos/o/r", json={})
    responses.get("https://api.github.com/repos/o/r/installation", status=404)
    responses.get("https://api.github.com/repos/o/down", body=requests.ConnectionError("down"))
    client = GitHubClient()

    @timing.timed("test_reads")
    def reads():
        client._send_once("GET", "/repos/o/r", None, params={"secret": "query"})
        client._send_once("GET", "/repos/o/r/installation", None)
        with pytest.raises(GitHubUnavailable):
            client._send_once("GET", "/repos/o/down", None)

    with caplog.at_level(logging.INFO), timing.work("test") as stats:
        reads()
    assert stats.github_calls == 3
    calls = lines(caplog, "github.requests")
    assert [(c["method"], c["path"], c["status"]) for c in calls] == [
        ("GET", "/repos/o/r", "200"),
        ("GET", "/repos/o/r/installation", "404"),
        ("GET", "/repos/o/down", "none"),
    ]
    assert all(c["step"] == "test_reads" and "duration_ms" in c and "wait_ms" in c for c in calls)
    assert calls[2]["error"] == "ConnectionError"
    [line] = timing_lines(caplog)
    assert line["github_calls"] == "3" and line["github_slowest"].startswith("GET /repos/o/")
    assert "query" not in caplog.text


@responses.activate
def test_a_persons_login_is_left_out_of_a_logged_path(caplog):
    paths = (
        "/repos/o/r/collaborators/a-person/permission",
        "/orgs/o/teams/t/memberships/a-person",
    )
    for path in paths:
        responses.get(f"https://api.github.com{path}", status=404)
    with caplog.at_level(logging.INFO), timing.work("test"):
        for path in paths:
            GitHubClient()._send_once("GET", path, None)
    assert [c["path"] for c in lines(caplog, "github.requests")] == [
        "/repos/o/r/collaborators/:login/permission",
        "/orgs/o/teams/t/memberships/:login",
    ]
    assert "a-person" not in caplog.text


@responses.activate
def test_a_download_host_that_is_down_is_logged_without_its_signed_address(caplog):
    responses.get(
        "https://api.github.com/repos/o/r/tarball/x",
        status=302,
        headers={"Location": "https://blob.example.net/signed-path?sig=SECRET"},
    )
    responses.get("https://blob.example.net/signed-path", body=requests.ConnectionError("down"))
    with caplog.at_level(logging.INFO), pytest.raises(GitHubUnavailable):
        GitHubClient()._open_download("/repos/o/r/tarball/x", "t")
    first, second = lines(caplog, "github.requests")
    assert (first["path"], first["status"]) == ("/repos/o/r/tarball/x", "302")
    assert (second["path"], second["status"]) == ("[blob.example.net]", "none")
    assert "signed-path" not in caplog.text and "SECRET" not in caplog.text


@responses.activate
def test_the_wait_for_a_turn_is_timed_apart_from_the_call():
    responses.get("https://api.github.com/repos/o/r", json={})
    for _ in range(5):
        assert _in_flight.acquire(timeout=1)
    freed = threading.Timer(0.1, _in_flight.release)
    freed.start()
    try:
        with timing.work("test") as stats:
            GitHubClient()._send_once("GET", "/repos/o/r", None)
    finally:
        freed.join()
        for _ in range(4):
            _in_flight.release()
    assert stats.github_wait_seconds >= 0.05
    assert stats.github_seconds < stats.github_wait_seconds


def test_a_pool_thread_attached_to_the_request_adds_to_its_counts():
    stats = timing.Stats()

    def work():
        with timing.attached(stats):
            timing.record_github("GET", "/x", 200, 0.5)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert stats.github_calls == 4
    assert stats.github_seconds == pytest.approx(2.0)


def test_nothing_is_counted_outside_a_request():
    timing.record_github("GET", "/x", 200, 0.5)  # no request: no error, nowhere to count
    assert timing.current() is None
