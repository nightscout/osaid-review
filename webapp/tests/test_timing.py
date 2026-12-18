"""The timing line: one per request, with the request's database queries, new connections and
GitHub calls, including those a pool thread makes for it; never a query string; nothing for
/healthz and /static/."""

import logging
import re
import threading

import pytest
import requests
import responses
from django.contrib.auth import get_user_model

from github.client import GitHubClient
from github.gateway import GitHubUnavailable
from osaid_review import timing

LINE = re.compile(
    r"request (?P<method>\S+) (?P<path>\S+) (?P<status>\d+) in \d+ ms; "
    r"db (?P<queries>\d+) queries \d+ ms, (?P<connections>\d+) new connections \d+ ms; "
    r"github (?P<calls>\d+) calls \d+ ms(?:; (?P<label>.+))?$"
)


def timing_lines(caplog) -> list[re.Match]:
    return [
        LINE.fullmatch(r.getMessage()) for r in caplog.records if r.name == "osaid_review.timing"
    ]


def test_a_request_is_one_line_with_its_path_and_never_its_query(client, db, caplog):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        response = client.get("/accounts/login/?next=/secret-signed-address")
    [line] = timing_lines(caplog)
    assert line is not None
    assert (line["method"], line["path"], line["status"]) == ("GET", "/accounts/login/", "200")
    assert "secret-signed-address" not in caplog.text
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/healthz", "/static/app.css"])
def test_the_probe_and_static_files_are_not_logged(client, caplog, path):
    with caplog.at_level(logging.INFO, logger="osaid_review.timing"):
        client.get(path)
    assert timing_lines(caplog) == []


@pytest.mark.django_db
def test_database_queries_count_towards_the_request_they_run_for():
    stats = timing.Stats()
    with timing.attached(stats):
        get_user_model().objects.count()
        get_user_model().objects.exists()
    assert stats.db_queries == 2
    get_user_model().objects.count()  # outside any request: counted nowhere
    assert stats.db_queries == 2


@responses.activate
def test_github_calls_are_counted_and_their_log_line_has_the_time(caplog):
    responses.get("https://api.github.com/repos/o/r/installation", status=404)
    responses.get("https://api.github.com/repos/o/r", body=requests.ConnectionError("down"))
    stats = timing.Stats()
    client = GitHubClient()
    with timing.attached(stats), caplog.at_level(logging.INFO, logger="github"):
        client._send_once("GET", "/repos/o/r/installation", None)
        with pytest.raises(GitHubUnavailable):
            client._send_once("GET", "/repos/o/r", None)
    assert stats.github_calls == 2
    assert re.search(r"github GET /repos/o/r/installation -> 404 in \d+ ms", caplog.text)
    assert re.search(r"github GET /repos/o/r failed: ConnectionError in \d+ ms", caplog.text)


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


def test_a_label_goes_at_the_end_of_the_line_and_only_inside_a_request():
    timing.label("outside")  # nothing to label: no error, nothing kept
    stats = timing.Stats()
    with timing.attached(stats):
        timing.label("mcp tools/call whoami")
    line = timing.line("POST", "/mcp", 200, 0.5, stats)
    assert line.endswith("github 0 calls 0 ms; mcp tools/call whoami")
    assert LINE.fullmatch(line)["label"] == "mcp tools/call whoami"
    assert LINE.fullmatch(timing.line("GET", "/", 200, 0.1, timing.Stats()))["label"] is None
