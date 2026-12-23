"""The Prometheus metrics: what a request and a GitHub call record, labels of few values (never
a repository name, a number or a path), and the remote-write push to Cockpit: a
snappy-compressed WriteRequest with the token in a header, never in a log."""

import logging
import struct

import cramjam
import pytest
import requests
import responses
from prometheus_client import REGISTRY

from osaid_review import metrics, timing

PUSH_URL = "https://example.metrics.cockpit.invalid/api/v1/push"
TOKEN = "cockpit-token-for-tests-SECRET"


def value(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ---------------------------------------------------------------- a minimal protobuf reader


def _varint(data: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, i
        shift += 7


def _fields(data: bytes) -> list[tuple[int, object]]:
    out, i = [], 0
    while i < len(data):
        key, i = _varint(data, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(data, i)
        elif wire == 1:
            v, i = struct.unpack("<d", data[i : i + 8])[0], i + 8
        elif wire == 2:
            length, i = _varint(data, i)
            v, i = data[i : i + length], i + length
        else:
            raise AssertionError(f"unexpected wire type {wire}")
        out.append((number, v))
    return out


def decode(body: bytes) -> list[tuple[dict[str, str], float, int]]:
    series = []
    for number, ts in _fields(body):
        assert number == 1
        labels, names, samples = {}, [], []
        for field, payload in _fields(ts):
            if field == 1:
                pair = dict(_fields(payload))
                name = pair[1].decode()
                labels[name] = pair[2].decode()
                names.append(name)
            else:
                sample = dict(_fields(payload))
                samples.append((sample[1], sample[2]))
        assert names == sorted(names)  # the protocol requires sorted labels
        [(v, stamp)] = samples
        series.append((labels, v, stamp))
    return series


# ---------------------------------------------------------------- labels


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/repos/nightscout/Trio/pulls/7/files", "/repos/:owner/:repo/pulls/:x/files"),
        ("/repos/LoopKit/Loop/installation", "/repos/:owner/:repo/installation"),
        ("/repos/a/b/contents/deep/path/file.swift", "/repos/:owner/:repo/contents/:path"),
        ("/repos/a/b/compare/main...feature", "/repos/:owner/:repo/compare/:x"),
        ("/orgs/nightscout/teams/devs/memberships/someone", "/orgs/:x/teams/:x/memberships/:x"),
        ("/app/installations/99/access_tokens", "/app/installations/:x/access_tokens"),
        ("/repositories/123456/pulls", "/repositories/:x/pulls"),
        ("/graphql", "/graphql"),
        ("/login/oauth/access_token", "/login/oauth/access_token"),
        ("[download]", "[download]"),
    ],
)
def test_a_github_path_becomes_an_endpoint_without_names_or_numbers(path, expected):
    assert metrics.endpoint(path) == expected


def test_a_request_is_counted_by_its_url_pattern_not_its_path(client, db):
    before = value("osaid_http_requests_total", method="GET", route="accounts/login/", status="200")
    client.get("/accounts/login/?next=/x")
    assert (
        value("osaid_http_requests_total", method="GET", route="accounts/login/", status="200")
        == before + 1
    )


def test_an_unknown_address_is_unmatched_not_its_path(client):
    client.get("/no-such-page/nightscout/Trio/7")
    labels = {
        sample.labels.get("route")
        for family in REGISTRY.collect()
        if family.name == "osaid_http_requests"
        for sample in family.samples
    }
    assert "unmatched" in labels
    assert not any("Trio" in (label or "") for label in labels)


def test_a_github_call_is_counted_with_its_endpoint_and_status():
    labels = {"method": "GET", "endpoint": "/repos/:owner/:repo/installation", "status": "404"}
    before = value("osaid_github_requests_total", **labels)
    timing.record_github("GET", "/repos/o/r/installation", 404, 0.3)
    assert value("osaid_github_requests_total", **labels) == before + 1
    no_answer = {**labels, "status": "none"}
    before = value("osaid_github_requests_total", **no_answer)
    timing.record_github("GET", "/repos/o/r/installation", None, 5.0)
    assert value("osaid_github_requests_total", **no_answer) == before + 1


def test_the_wait_before_a_github_call_is_counted_apart_from_the_call():
    labels = {"method": "GET", "endpoint": "/repos/:owner/:repo/installation"}
    waited = value("osaid_github_wait_seconds_sum")
    called = value("osaid_github_request_duration_seconds_sum", **labels)
    timing.record_github("GET", "/repos/o/r/installation", 200, 0.25, 2.0)
    assert value("osaid_github_wait_seconds_sum") == pytest.approx(waited + 2.0)
    assert value("osaid_github_request_duration_seconds_sum", **labels) == pytest.approx(
        called + 0.25
    )


# ---------------------------------------------------------------- remote-write


def test_the_write_request_encodes_every_sample_with_sorted_labels():
    body = metrics.encode(
        [([("__name__", "up"), ("job", "j"), ("instance", "h-1")], 1.5)], 1_700_000_000_123
    )
    [(labels, v, stamp)] = decode(body)
    assert labels == {"__name__": "up", "instance": "h-1", "job": "j"}
    assert v == 1.5
    assert stamp == 1_700_000_000_123


@responses.activate
def test_a_push_sends_the_registry_snappy_compressed_with_the_token_in_a_header(caplog):
    responses.post(PUSH_URL, status=204)
    timing.record_github("GET", "/repos/o/r/pulls", 200, 0.2)
    pusher = metrics.Pusher(PUSH_URL, TOKEN, 60)
    with caplog.at_level(logging.DEBUG):
        assert pusher.push() is True
    [call] = responses.calls
    assert call.request.headers["X-Token"] == TOKEN
    assert call.request.headers["Content-Encoding"] == "snappy"
    assert call.request.headers["Content-Type"] == "application/x-protobuf"
    series = decode(bytes(cramjam.snappy.decompress_raw(call.request.body)))
    names = {labels["__name__"] for labels, _, _ in series}
    assert "osaid_github_requests_total" in names
    assert all(labels["job"] == "osaid-review" and labels["instance"] for labels, _, _ in series)
    assert not any(name.endswith("_created") for name in names)
    assert TOKEN not in caplog.text


@responses.activate
def test_a_failed_push_is_logged_without_the_token_and_does_not_raise(caplog):
    responses.post(PUSH_URL, body=requests.ConnectionError("down"))
    with caplog.at_level(logging.WARNING):
        assert metrics.Pusher(PUSH_URL, TOKEN, 60).push() is False
    assert "metrics push failed: ConnectionError" in caplog.text
    assert TOKEN not in caplog.text


def test_nothing_is_pushed_without_an_address_and_a_token():
    assert metrics.start_pushing("", TOKEN, 60) is False
    assert metrics.start_pushing(PUSH_URL, "", 60) is False
