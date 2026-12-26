"""GitHub's webhook (pulls.webhook) and reading what its events changed (pulls.events)."""

import hashlib
import hmac
import json
import logging
import threading
from dataclasses import replace
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.core.management import call_command
from django.test import Client

from github import GitHubUnavailable
from github.fixtures import simulate_outage
from github.gateway import RowFacts
from pulls import events, sync, webhook
from pulls.models import GitHubEvent, PullRequest, Repository
from tests.pulls_helpers import Spy, discover, shipped_gateway

URL = "/webhooks/github"
SECRET = "a webhook secret"
TRIO = "nightscout/Trio"
KIT = "jwoglom/TandemKit"

pytestmark = pytest.mark.django_db


@pytest.fixture
def woken(monkeypatch):
    """How often the reading thread was asked for; none is started."""
    calls = []
    monkeypatch.setattr(events, "wake", lambda: calls.append(1))
    return calls


@pytest.fixture
def spy(use_gateway, clock, settings, woken):
    settings.GITHUB_WEBHOOK_SECRET = SECRET
    spy = use_gateway(Spy(shipped_gateway()))
    discover()
    sync.refresh([TRIO, KIT])
    spy.reset()
    return spy


def signature(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def send(event, payload, *, delivery="d-1", signed_with=SECRET, client=None):
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery}
    if signed_with:
        headers["X-Hub-Signature-256"] = signature(body, signed_with)
    client = client or Client(enforce_csrf_checks=True)
    return client.post(URL, data=body, content_type="application/json", headers=headers)


def pull_event(repo=TRIO, action="opened", **more):
    return {"action": action, "repository": {"full_name": repo}, **more}


def check_event(sha, repo=TRIO, action="completed"):
    return pull_event(repo, action, check_run={"head_sha": sha, "name": "Build"})


def head(number, repo=TRIO) -> str:
    return PullRequest.objects.get(repository__full_name=repo, number=number).head_sha


def failing(number, sha) -> RowFacts:
    return RowFacts(number, sha, "failure", 1, 0, 2, "approved", 2, 10, 4)


# ---------------------------------------------------------------- receiving


def test_the_signature_is_githubs():
    # the example GitHub's documentation gives to check an implementation with
    given = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert webhook.signed("It's a Secret to Everybody", b"Hello, World!", given)
    assert not webhook.signed("another", b"Hello, World!", given)
    assert not webhook.signed("It's a Secret to Everybody", b"Hello, World?", given)


def test_a_signed_event_is_saved_and_read_after_the_answer(spy, woken):
    response = send("pull_request", pull_event())
    assert response.status_code == 202
    event = GitHubEvent.objects.get()
    assert (event.event, event.action, event.repository.full_name) == (
        "pull_request",
        "opened",
        TRIO,
    )
    assert event.handled_at is None
    assert woken == [1]
    assert spy.calls == []


def test_without_a_secret_there_is_no_webhook(spy, woken, settings):
    settings.GITHUB_WEBHOOK_SECRET = ""
    assert send("pull_request", pull_event()).status_code == 404
    assert send("pull_request", pull_event(), signed_with="").status_code == 404
    assert not GitHubEvent.objects.exists() and woken == []


@pytest.mark.parametrize("signed_with", ["", "someone else's secret"])
def test_an_unsigned_or_wrongly_signed_delivery_is_refused(spy, woken, signed_with):
    assert send("pull_request", pull_event(), signed_with=signed_with).status_code == 403
    assert not GitHubEvent.objects.exists() and woken == []


def test_a_signature_that_is_not_ascii_is_refused(spy):
    response = Client().post(
        URL, data=b"{}", content_type="application/json", HTTP_X_HUB_SIGNATURE_256="sha256=é"
    )
    assert response.status_code == 403


def test_a_repeated_delivery_is_saved_once(spy, woken):
    assert send("pull_request", pull_event()).status_code == 202
    assert send("pull_request", pull_event()).status_code == 200
    assert GitHubEvent.objects.count() == 1 and woken == [1]


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("ping", {"zen": "Keep it logically awesome."}),
        ("push", pull_event()),
        ("check_run", check_event("a" * 40, action="requested_action")),
        ("pull_request", pull_event("someone/unknown")),
        ("pull_request", {"action": "opened"}),
        ("pull_request", {"action": "opened", "repository": "nightscout"}),
    ],
)
def test_what_changes_no_list_is_answered_and_not_saved(spy, woken, event, payload):
    assert send(event, payload).status_code == 200
    assert not GitHubEvent.objects.exists() and woken == []


def test_the_payload_may_come_as_a_form(spy, woken):
    form = urlencode({"payload": json.dumps(pull_event())}).encode()
    response = Client().post(
        URL,
        data=form,
        content_type="application/x-www-form-urlencoded",
        headers={
            "X-Hub-Signature-256": signature(form),
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "d-1",
        },
    )
    assert response.status_code == 202 and woken == [1]


def test_the_address_takes_webhook_posts_only(spy, client):
    assert client.get(URL).status_code == 405
    for body in (b"not json", b"[1]"):
        response = client.post(
            URL,
            data=body,
            content_type="application/json",
            headers={"X-Hub-Signature-256": signature(body), "X-GitHub-Event": "ping"},
        )
        assert response.status_code == 400
    assert send("pull_request", pull_event(), delivery="x" * 65).status_code == 400


def test_a_renamed_repository_is_found_by_its_id(spy):
    Repository.objects.filter(full_name=TRIO).update(github_id=424242)
    payload = {"action": "opened", "repository": {"id": 424242, "full_name": "nightscout/New"}}
    assert send("pull_request", payload).status_code == 202
    assert GitHubEvent.objects.get().repository.full_name == TRIO


def test_nothing_of_a_delivery_is_logged(spy, caplog):
    with caplog.at_level(logging.DEBUG):
        send("pull_request", pull_event(pull_request={"title": "A private title"}))
        send("pull_request", pull_event("secret-org/secret-repo"), delivery="d-2")
    assert "A private title" not in caplog.text and "secret-org" not in caplog.text


# ---------------------------------------------------------------- reading


def test_a_pull_request_event_reads_its_repository_and_no_other(spy):
    gateway = spy.inner
    changed = next(p for p in gateway.pulls if (p.repo, p.number) == (TRIO, 9001))
    gateway.pulls[gateway.pulls.index(changed)] = replace(
        changed, title="A new title", head_sha="f" * 40
    )
    send("pull_request", pull_event(action="synchronize"))
    assert events.run_once() is None
    assert [call[:2] for call in spy.calls] == [("list_open_pulls", TRIO), ("row_facts", TRIO)]
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert (pr.title, pr.head_sha, pr.facts_sha) == ("A new title", "f" * 40, "f" * 40)
    assert GitHubEvent.objects.get().handled_at is not None
    spy.reset()
    assert events.run_once() is None
    assert spy.calls == []


@pytest.mark.parametrize("event", ["check_run", "status"])
def test_a_check_on_a_head_commit_reads_the_facts_of_an_unchanged_list(spy, event):
    sha = head(9001)
    spy.inner.facts[(TRIO, 9001)] = failing(9001, sha)
    payload = check_event(sha) if event == "check_run" else {**pull_event(), "sha": sha}
    send(event, payload)
    events.run_once()
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert (pr.checks_state, pr.checks_failed) == ("failure", 1)
    # not a press of Refresh: nobody's is held back
    assert Repository.objects.get(full_name=TRIO).refreshed_at is None


def test_a_check_on_another_commit_reads_nothing(spy):
    send("check_run", check_event("0" * 40))
    assert events.run_once() is None
    assert spy.calls == [] and not GitHubEvent.objects.exists()


def test_a_burst_is_one_read_and_what_comes_soon_after_waits(spy, clock, settings):
    settings.PULLS_EVENT_SECONDS = 20
    sha = head(9001)
    for n in range(10):
        send("check_run", check_event(sha), delivery=f"first-{n}")
    assert events.run_once() is None
    assert spy.count("row_facts") == 1

    clock.advance(5)
    send("check_run", check_event(sha), delivery="later")
    send("check_run", check_event(head(9004, KIT), KIT), delivery="another-repository")
    assert events.run_once() == pytest.approx(15)
    assert spy.count("row_facts") == 2  # the other repository did not wait
    clock.advance(15)
    assert events.run_once() is None
    assert spy.count("row_facts") == 3
    assert not GitHubEvent.objects.filter(handled_at=None).exists()


def test_events_another_worker_took_are_not_read_again(spy, monkeypatch):
    send("pull_request", pull_event())
    real = events.background.repos

    def taken_meanwhile():
        GitHubEvent.objects.update(taken_until=events.clock.now() + timedelta(seconds=120))
        return real()

    monkeypatch.setattr(events.background, "repos", taken_meanwhile)
    events.run_once()
    assert spy.calls == []


def test_events_another_worker_deleted_meanwhile_are_left_alone(spy, monkeypatch):
    send("check_run", check_event("0" * 40))
    real = events.background.repos

    def deleted_meanwhile():
        GitHubEvent.objects.all().delete()
        return real()

    monkeypatch.setattr(events.background, "repos", deleted_meanwhile)
    assert events.run_once() is None
    assert spy.calls == []


def test_events_that_come_during_another_workers_read_wait_for_it(spy, clock, settings):
    settings.PULLS_EVENT_SECONDS = 20
    send("pull_request", pull_event())
    GitHubEvent.objects.update(taken_until=clock.current + timedelta(seconds=120))
    send("pull_request", pull_event(), delivery="d-2")
    assert events.run_once() == 20 and spy.calls == []
    GitHubEvent.objects.filter(delivery="d-1").update(handled_at=clock.current, taken_until=None)
    clock.advance(20)
    assert events.run_once() is None and spy.count("list_open_pulls") == 1


def test_events_of_a_read_that_a_restart_cut_off_are_read_again(spy, clock, monkeypatch):
    send("pull_request", pull_event())

    def cut_off(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(sync, "refresh_changed", cut_off)
        with pytest.raises(SystemExit):
            events.run_once()
    assert GitHubEvent.objects.get().handled_at is None
    assert events.run_once() is not None and spy.calls == []  # it may be another worker's still
    clock.advance(events.TAKEN_SECONDS)
    assert events.run_once() is None
    assert spy.count("list_open_pulls") == 1
    assert GitHubEvent.objects.get().handled_at is not None


def test_a_repository_no_project_lists_is_not_read(spy):
    Repository.objects.create(full_name="someone/a-fork")
    assert send("pull_request", pull_event("someone/a-fork")).status_code == 202
    events.run_once()
    assert spy.calls == [] and not GitHubEvent.objects.exists()


def test_a_read_that_failed_is_tried_again(spy, clock, settings):
    settings.PULLS_EVENT_SECONDS = 20
    simulate_outage(True)
    send("pull_request", pull_event())
    assert events.run_once() == 20
    assert Repository.objects.get(full_name=TRIO).last_error_at is not None
    assert PullRequest.objects.filter(repository__full_name=TRIO, state="open").count() == 3
    spy.reset()
    clock.advance(5)
    assert events.run_once() == 15 and spy.calls == []

    simulate_outage(False)
    clock.advance(15)
    assert events.run_once() is None
    assert spy.count("list_open_pulls") == 1
    assert Repository.objects.get(full_name=TRIO).last_error_at is None
    assert GitHubEvent.objects.get().handled_at is not None


def test_checks_that_could_not_be_read_are_tried_again(spy, clock, monkeypatch):
    sha = head(9001)
    send("check_run", check_event(sha))

    def down(*args):
        raise GitHubUnavailable("down")

    with monkeypatch.context() as patch:
        patch.setattr(spy.inner, "row_facts", down)
        assert events.run_once() is not None
    spy.inner.facts[(TRIO, 9001)] = failing(9001, sha)
    clock.advance(20)
    assert events.run_once() is None
    pr = PullRequest.objects.get(repository__full_name=TRIO, number=9001)
    assert pr.checks_state == "failure"


def test_an_outage_that_lasts_is_left_to_the_timers(spy, clock, settings):
    simulate_outage(True)
    send("pull_request", pull_event())
    assert events.run_once() is not None
    clock.advance(settings.PULLS_SYNC_SECONDS)
    assert events.run_once() is None
    assert GitHubEvent.objects.get().handled_at is not None


def test_waking_reads_in_a_thread(monkeypatch):
    read = threading.Event()
    monkeypatch.setattr(events, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(events, "run_once", read.set)
    events.wake()
    assert read.wait(5)


def test_the_migrations_are_up_to_date_with_the_models():
    call_command("makemigrations", "pulls", check=True, dry_run=True)


def test_events_are_deleted_an_hour_after_they_were_handled(spy, clock):
    send("pull_request", pull_event())
    events.run_once()
    clock.advance(1800)
    send("pull_request", pull_event(), delivery="d-2")
    events.run_once()
    assert GitHubEvent.objects.count() == 2
    clock.advance(1801)
    send("pull_request", pull_event(), delivery="d-3")
    events.run_once()  # each read clears what is old by then
    assert set(GitHubEvent.objects.values_list("delivery", flat=True)) == {"d-2", "d-3"}


def test_an_event_still_waiting_is_never_deleted_as_old(spy, clock):
    send("pull_request", pull_event())
    clock.advance(7 * 86400)
    assert events.prune() == 0
    assert GitHubEvent.objects.count() == 1


def test_a_backlog_is_deleted_in_batches(spy, clock, monkeypatch):
    monkeypatch.setattr(events, "PRUNE_BATCH", 2)
    for n in range(5):
        send("pull_request", pull_event(), delivery=f"d-{n}")
    GitHubEvent.objects.update(handled_at=clock.current)
    clock.advance(3601)
    assert events.prune(batches=1) == 2
    assert events.prune() == 3
    assert not GitHubEvent.objects.exists()


def test_a_delivery_repeated_after_its_event_is_gone_is_one_more_read(spy, clock):
    send("pull_request", pull_event())
    events.run_once()
    clock.advance(3601)
    assert events.prune() == 1
    spy.reset()
    assert send("pull_request", pull_event()).status_code == 202
    assert events.run_once() is None
    assert spy.count("list_open_pulls") == 1
