"""Autofill on the pages: the buttons on the Agentic testing tab, the Manual page, asking for an
autofill, and its page while it runs, once it has filled the form, and when it failed."""

import re
import socket
from datetime import timedelta

import pytest
from django.utils import timezone

from autofill import backends, runner
from autofill.models import FAILED, QUEUED, RUNNING, SUCCEEDED, Autofill
from github.fixtures import simulate_outage
from osaid_review.csp import POLICY
from runs.models import TestRun
from tests.autofill_helpers import TANDEM_HEAD, person, recorded_answer
from tests.pulls_helpers import (
    body,
    form_card,
    github_says,
    listed_tests,
    post,
    switch,
    words_of,
)

PR = "/pr/jwoglom/TandemKit/9004/"
TAB = PR + "testing/?project=trio"
MANUAL = PR + "testing/new/?project=trio&strategy=simulator"
ASK = PR + "testing/autofill/"
TRIO = {"project": "trio", "strategy": "simulator"}


@pytest.fixture(autouse=True)
def _quiet(settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path
    settings.AUTOFILL_BACKEND = "auto"  # offline: the stand-in
    monkeypatch.setattr(backends, "_pause", lambda seconds: None)


@pytest.fixture
def spawned(monkeypatch):
    """The background process, not started: the autofills it would have run."""
    started: list[int] = []
    monkeypatch.setattr(runner, "spawn", lambda autofill: started.append(autofill.pk))
    return started


@pytest.fixture
def inline(monkeypatch):
    """The background process, run there and then (the offline stand-in, end to end)."""
    monkeypatch.setattr(runner, "spawn", lambda autofill: runner.run_autofill(autofill.pk))


def head_link() -> str:
    """The commit an autofill read, as its page links it: to that commit's page here, by its
    full sha, which is the title too."""
    href = f"{PR}commits/{TANDEM_HEAD}/?project=trio"
    return f'<a class="sha mono" href="{href}" title="{TANDEM_HEAD}">{TANDEM_HEAD[:7]}</a>'


def ask(client, **values):
    return post(client, ASK, **{**TRIO, **values})


def the_one() -> Autofill:
    return Autofill.objects.get()


def filled(client, **fields) -> Autofill:
    """A succeeded autofill of TandemKit#9004 by the signed-in example-dev, as the recorded
    session answered (after the form's checks)."""
    client.get(TAB)  # saves the pull request
    from autofill import answer
    from registry import get_registry

    strategy = get_registry().project("trio").strategy("simulator")
    values, reasons = answer.check(strategy, "jwoglom/TandemKit", "other", recorded_answer())
    from pulls.models import PullRequest

    pull = PullRequest.objects.get(repository__full_name="jwoglom/TandemKit", number=9004)
    return Autofill.objects.create(
        **{
            "pull": pull,
            "project_key": "trio",
            "strategy_key": "simulator",
            "repo": "jwoglom/TandemKit",
            "number": 9004,
            "head_sha": TANDEM_HEAD,
            "role": "other",
            "form_repo": "jwoglom/TandemKit",
            "requested_by": person("example-dev"),
            "requested_login": "example-dev",
            "status": SUCCEEDED,
            "backend": "claude",
            "model": "claude-opus-5-5",
            "values": values,
            "reasons": reasons,
            "finished_at": timezone.now(),
            **fields,
        }
    )


# ---------------------------------------------------------------- the tab


def test_each_test_has_autofill_and_manual_where_the_person_can_start_it(local_client):
    html = body(local_client.get(TAB))
    # example-dev starts Trio's tests; Loop's they may only view, so its command alone
    assert listed_tests(html) == [("trio/simulator", True, True), ("loop/simulator", True, False)]
    actions = html.split('class="run-card-foot"')[1].split("</div>")[0]
    assert actions.index("Autofill</button>") < actions.index(">Manual</a>")
    assert html.count('class="run-card-foot"') == 2  # one footer a card


def test_no_autofill_where_the_server_has_none_or_the_strategy_does_not_set_it_up(
    local_client, settings, use_registry
):
    settings.AUTOFILL_BACKEND = "off"
    assert listed_tests(body(local_client.get(TAB))) == [
        ("trio/simulator", True, False),
        ("loop/simulator", True, False),
    ]
    settings.AUTOFILL_BACKEND = "auto"
    from tests.pulls_helpers import FORKS_ON

    block = (
        "[projects.trio.strategies.simulator.autofill]\n"
        'facts = "autofill/trio-simulator.md"   # relative to webapp/config/\n'
        "rail_button = true                      # the side rail's button for this test autofills\n"
    )
    assert block in FORKS_ON
    use_registry(FORKS_ON.replace(block, ""))
    html = body(local_client.get(TAB))
    assert listed_tests(html) == [("trio/simulator", True, False)]


def test_a_person_who_may_only_view_gets_manual_for_the_command_but_no_autofill(local_client):
    switch(local_client, "another-example")  # Loop's people: Trio's test is view only
    html = body(local_client.get(TAB))
    assert listed_tests(html) == [("trio/simulator", True, False), ("loop/simulator", True, True)]
    assert "You can still copy the command and run it yourself." in words_of(html, "trio/simulator")
    response = ask(local_client)
    assert response.status_code == 403
    assert "Autofill is for people who can start this test." in body(response)
    assert not Autofill.objects.exists()


def actions_of(html: str, value: str) -> str:
    """The footer of one test on the tab: its buttons and links."""
    card = html.split(f'data-test="{value}">')[1].split("</li>")[0]
    return card.split('class="run-card-foot">')[1].split("</div>")[0]


def test_the_tabs_first_button_opens_the_persons_latest_autofill_of_each_test(local_client):
    autofill = filled(local_client)
    actions = actions_of(body(local_client.get(TAB)), "trio/simulator")
    use = re.search(r'<a class="btn btn-ico" href="([^"]*)"><svg[^>]*>.*?</svg>(.*?)</a>', actions)
    assert use.groups() == (autofill.path, "Use existing autofill")
    assert "Autofill</button>" not in actions  # Autofill gives way to it
    # then Manual, then a link that asks for another: a POST with its CSRF token
    assert actions.index("Use existing autofill") < actions.index(">Manual</a>")
    assert actions.index(">Manual</a>") < actions.index(">Create new autofill</button>")
    assert '<button type="submit" class="linkbtn">Create new autofill</button>' in actions
    assert f'action="{ASK}"' in actions and 'name="csrfmiddlewaretoken"' in actions
    assert (
        'name="project" value="trio"' in actions and 'name="strategy" value="simulator"' in actions
    )

    # while it runs, the button says so, and asking again would only open it: no link
    Autofill.objects.filter(pk=autofill.pk).update(status=RUNNING)
    actions = actions_of(body(local_client.get(TAB)), "trio/simulator")
    assert re.search(
        rf'<a class="btn btn-ico" href="{autofill.path}"><svg[^>]*>.*?</svg>Autofilling…</a>',
        actions,
    )
    assert ">Manual</a>" in actions
    assert "Create new autofill" not in actions and "Autofill</button>" not in actions
    # one still running for an older commit: a new one is for the head, so the link is back
    Autofill.objects.filter(pk=autofill.pk).update(head_sha="0" * 40)
    actions = actions_of(body(local_client.get(TAB)), "trio/simulator")
    assert "Autofilling…</a>" in actions and ">Create new autofill</button>" in actions

    # a failed one has nothing to use: Autofill is back, and the link says why it failed
    Autofill.objects.filter(pk=autofill.pk).update(status=FAILED, head_sha=TANDEM_HEAD)
    actions = actions_of(body(local_client.get(TAB)), "trio/simulator")
    assert actions.index("Autofill</button>") < actions.index(">Manual</a>")
    assert f'<a href="{autofill.path}">Last autofill</a>' in actions
    assert "Use existing autofill" not in actions and "Create new autofill" not in actions

    switch(local_client, "sample-contributor")  # someone else's is not theirs to see
    html = body(local_client.get(TAB))
    assert autofill.path not in html and "Use existing autofill" not in html


def test_create_new_autofill_is_off_with_the_daily_limit(local_client, spawned):
    for _ in range(runner.DAILY_LIMIT):
        ask(local_client)
        Autofill.objects.update(status=SUCCEEDED)
    actions = actions_of(body(local_client.get(TAB)), "trio/simulator")
    assert "Use existing autofill</a>" in actions
    assert '<button type="submit" class="linkbtn" disabled>Create new autofill</button>' in actions


# ---------------------------------------------------------------- the side rail's button


def rail_tests(client, address: str = PR + "?project=trio") -> str:
    """The rail's Agentic tests card."""
    return body(client.get(address)).split('id="agentic-rail-title"')[1].split("</section>")[0]


SPARKLE = r'<svg class="ico" aria-hidden="true"><use href="#i-sparkle"/></svg>'


def test_the_rail_autofills_the_first_test_while_there_is_none(local_client, spawned):
    for tab in ("", "review/"):
        card = rail_tests(local_client, f"{PR}{tab}?project=trio")
        assert "Not tested yet." in card
        assert f'<form method="post" action="{ASK}"' in card and "csrfmiddlewaretoken" in card
        assert 'name="project" value="trio"' in card and 'name="strategy" value="simulator"' in card
        assert re.search(
            rf'<button type="submit" class="btn btn-ico btn-s">{SPARKLE}Trio Simulator Test<', card
        )
        assert 'id="i-sparkle"' in body(local_client.get(f"{PR}{tab}"))  # the icon it draws
    # the Agentic tests tab has the picker, so its card has no second button
    card = rail_tests(local_client, TAB)
    assert "Not tested yet." in card and "<form" not in card and "btn" not in card


def test_the_rails_button_opens_the_autofill_there_is(local_client):
    autofill = filled(local_client)
    opens = rf'<a class="btn btn-ico btn-s" href="{autofill.path}">{SPARKLE}'
    card = rail_tests(local_client)
    assert re.search(opens + "Use existing autofill</a>", card) and "<form" not in card
    Autofill.objects.update(status=RUNNING)
    card = rail_tests(local_client)
    assert re.search(opens + "Autofilling…</a>", card) and "<form" not in card
    Autofill.objects.update(status=FAILED)  # nothing to use: ask again
    card = rail_tests(local_client)
    assert "Trio Simulator Test</button>" in card and autofill.path not in card


def plain(label: str, project: str) -> str:
    form = f"{PR}testing/new/?project={project}&amp;strategy=simulator"
    return f'<a class="btn quiet btn-s" href="{form}">{label}</a>'


def test_the_rails_button_opens_the_empty_form_where_it_cannot_autofill(
    local_client, settings, spawned
):
    trio = plain("Trio Simulator Test", "trio")
    settings.AUTOFILL_BACKEND = "off"
    card = rail_tests(local_client)
    assert trio in card and "<form" not in card and "i-sparkle" not in card
    settings.AUTOFILL_BACKEND = "auto"
    for _ in range(runner.DAILY_LIMIT):
        ask(local_client)
        Autofill.objects.update(status=FAILED)
    card = rail_tests(local_client)
    assert trio in card and "<form" not in card  # the day's autofills are used up
    switch(local_client, "another-example")  # Trio's test is view only: the form has its command
    card = rail_tests(local_client)
    assert trio in card and "<form" not in card
    # Loop's test, which they could autofill, does not ask for the rail's button
    card = rail_tests(local_client, PR + "?project=loop")
    assert plain("Loop Simulator Test", "loop") in card and "i-sparkle" not in card


def test_the_rail_has_no_button_for_a_closed_pull_request_or_one_with_no_test(
    local_client, monkeypatch, use_registry
):
    github_says(monkeypatch, "jwoglom/TandemKit", 9004, state="closed")
    card = rail_tests(local_client)
    assert "Not tested yet." in card and "btn" not in card
    from tests.pulls_helpers import NO_LOOP_TEST

    use_registry(NO_LOOP_TEST)
    card = rail_tests(local_client, "/pr/LoopKit/Loop/9010/")
    assert "Not tested yet." in card and "btn" not in card


# ---------------------------------------------------------------- the Manual page


def test_manual_is_the_strategys_form_under_the_pull_requests_heading(local_client):
    html = body(local_client.get(MANUAL))
    assert '<h1 class="m-h1 pr-pin-title">Settings screen: show time of last pump contact' in html
    tabs = html.split('<nav class="pr-tabs"')[1].split("</nav>")[0]
    here = re.search(r'<a [^>]*aria-current="page"[^>]*>(.*?)</a>', tabs).group(1)
    assert here.endswith("Agentic tests")  # the tab it belongs to
    card = form_card(html)
    assert '<p class="run-card-title">Trio · Simulator test</p>' in card
    assert 'name="f_agent_instructions"' in card and "Review and start" in card
    assert '<form method="post" action="/pr/jwoglom/TandemKit/9004/test/"' in html
    assert "Autofill" not in html and "hint-why" not in html  # no agent anywhere
    assert "Tests of this pull request" not in html  # the tab's table stays on the tab


# ---------------------------------------------------------------- asking for one


def test_autofill_makes_a_row_starts_it_and_opens_its_page(local_client, spawned):
    response = ask(local_client)
    autofill = the_one()
    assert response.status_code == 302 and response["Location"] == autofill.path
    assert autofill.path == f"{PR}testing/autofill/{autofill.pk}/"
    assert spawned == [autofill.pk]
    assert (autofill.status, autofill.backend, autofill.model) == (QUEUED, "fake", "stand-in")
    assert (autofill.project_key, autofill.strategy_key) == ("trio", "simulator")
    assert (autofill.repo, autofill.number, autofill.head_sha) == (
        "jwoglom/TandemKit",
        9004,
        TANDEM_HEAD,
    )
    assert (autofill.role, autofill.form_repo) == ("other", "jwoglom/TandemKit")
    assert autofill.requested_login == "example-dev"
    assert not TestRun.objects.exists()  # it starts no test


def test_autofill_is_a_post_with_its_csrf_token(local_client, spawned):
    assert local_client.get(ASK).status_code == 405
    assert local_client.post(ASK, TRIO).status_code == 403  # no token
    assert not Autofill.objects.exists()


def test_a_pending_one_for_the_same_test_and_commit_is_opened_instead(local_client, spawned):
    first = ask(local_client)["Location"]
    again = ask(local_client)
    assert again.status_code == 302 and again["Location"] == first
    assert Autofill.objects.count() == 1 and len(spawned) == 1
    # once it has ended, a new one
    Autofill.objects.update(status=SUCCEEDED)
    assert ask(local_client)["Location"] != first
    assert Autofill.objects.count() == 2


def test_the_daily_limit_is_stated_and_the_button_is_off(local_client, spawned):
    for _ in range(runner.DAILY_LIMIT):
        ask(local_client)
        Autofill.objects.update(status=FAILED)
    oldest = Autofill.objects.order_by("created_at").first()
    when = timezone.localtime(oldest.created_at + timedelta(hours=24)).strftime("%H:%M")
    response = ask(local_client)
    assert response.status_code == 429
    sentence = f"You have used your 20 autofills for today. The next is available at {when}."
    assert sentence in body(response)
    assert Autofill.objects.count() == runner.DAILY_LIMIT
    html = body(local_client.get(TAB))
    assert sentence in html
    assert re.search(r'class="btn btn-ico" disabled><svg[^>]*>.*?</svg>Autofill</button>', html)
    assert ">Manual</a>" in html  # the form by hand stays open
    # each person counts their own
    switch(local_client, "sample-contributor")
    assert ask(local_client).status_code == 302


def test_github_down_mirrors_the_pull_request_pages(local_client, spawned):
    local_client.get("/strategies/")  # signed in, and the access read, before the outage
    simulate_outage(True)  # the pull request never opened: nothing saved to show
    try:
        response = ask(local_client)
    finally:
        simulate_outage(False)
    assert response.status_code == 503
    assert "GitHub could not be reached just now, so this pull request cannot be shown." in body(
        response
    )
    local_client.get(TAB)  # saved now: the tab, with the heading's notice and the reason
    simulate_outage(True)
    try:
        response = ask(local_client)
    finally:
        simulate_outage(False)
    html = body(response)
    assert response.status_code == 503 and "Run a test" in html
    assert "GitHub could not be reached just now, so nothing was started." in html
    assert not Autofill.objects.exists() and spawned == []


# ---------------------------------------------------------------- its page


def test_while_it_runs_the_page_says_what_the_agent_did_and_follows_it(local_client, spawned):
    page = ask(local_client)["Location"]
    Autofill.objects.update(
        status=RUNNING,
        trace=[
            {"at": 1.0, "kind": "start", "text": "Started claude-opus-5-5"},
            {"at": 2.0, "kind": "tool", "text": "Read context/pr.md"},
            {"at": 3.5, "kind": "tool", "text": "Read Sources/…/TandemKitFillTubingView.swift"},
            {"at": 4.0, "kind": "text", "text": "The alert comes after Done."},
            {"at": 5.0, "kind": "tool", "text": "Searched 'Resume delivery'"},
        ],
    )
    response = local_client.get(page)
    html = body(response)
    assert response.status_code == 200
    assert '<noscript><meta http-equiv="refresh" content="5"></noscript>' in html
    # what followSession in app.js replaces as it changes
    assert " data-follow>" in html
    assert re.findall(r'data-live="([a-z-]+)"', html) == ["tab", "when", "steps"]
    assert "<title>Autofilling: Settings screen" in html
    assert "Autofilling</p>" in html and "<p>Trio · Simulator test</p>" in html
    steps = re.findall(r"<li>(.*?)</li>", html.split('class="autofill-steps"')[1])
    assert steps == [
        "Read context/pr.md",
        "Read Sources/…/TandemKitFillTubingView.swift",
        "The alert comes after Done.",
        "Searched &#x27;Resume delivery&#x27;",
    ]
    assert re.search(rf'<span data-live="when">\d+ s</span> · {re.escape(head_link())}</p>', html)
    assert f'<a href="{MANUAL.replace("&", "&amp;")}">Fill in manually</a>' in html
    assert "strategy-form" not in html
    # the script is app.js, which the policy allows
    assert response["Content-Security-Policy"] == POLICY
    assert "<script>" not in html and response["Cache-Control"] == "private, no-store"


def test_once_filled_the_form_has_its_values_and_each_reason(local_client):
    autofill = filled(local_client)
    response = local_client.get(autofill.path)
    html = body(response)
    assert '<meta http-equiv="refresh"' not in html and "data-follow" not in html
    assert (
        f"Filled by claude-opus-5-5 from {head_link()}. Check every value before you start."
    ) in html
    card = form_card(html)
    assert "1. Settings &gt; Devices &gt; Insulin Pump &gt; Tandem Mobi &gt; Fill Tubing." in card
    assert re.search(r'name="f_agent_minutes" value="45"[^>]* checked', card)
    assert re.search(r'name="f_pump_setup" value="preseed"[^>]* checked', card)
    assert (
        '<span class="sr-only">Autofill: </span>Fill Tubing takes several steps and a held button.'
    ) in card
    assert "Nothing on the watch changes." in card
    assert re.search(r'aria-describedby="id_trio_simulator_f_agent_minutes-why"', card)
    # it is only a form: it goes through the confirm step
    assert '<form method="post" action="/pr/jwoglom/TandemKit/9004/test/"' in html
    assert "has new commits" not in html
    confirm = post(
        local_client,
        PR + "test/",
        **TRIO,
        runner="actions",
        **{f"f_{k}": str(v) for k, v in autofill.values.items()},
    )
    assert "Start this test?" in body(confirm) and not TestRun.objects.exists()


USAGE = {
    "turns": 11,
    "tool_calls": 9,
    "total_cost_usd": 0.2639994,
    "input_tokens": 14,
    "output_tokens": 3073,
    "cache_creation_input_tokens": 22765,
    "cache_read_input_tokens": 101817,
}
NOTE = f"<span>Filled by claude-opus-5-5 from {head_link()}"


def test_the_filled_line_has_the_tokens_and_cost_and_the_turns_in_a_tooltip(local_client):
    html = body(local_client.get(filled(local_client, usage=USAGE).path))
    assert (
        f'{NOTE} · <span title="11 turns, 9 tool calls">'
        "124,596 tokens in, 3,073 out · $0.26</span>. Check every value before you start."
    ) in html


def test_the_filled_line_leaves_out_what_is_not_known(local_client):
    cost_only = {"total_cost_usd": 0.5, "turns": 3, "tool_calls": 2}
    html = body(local_client.get(filled(local_client, usage=cost_only).path))
    assert f'{NOTE} · <span title="3 turns, 2 tool calls">$0.50</span>. Check' in html
    tokens_only = {k: v for k, v in USAGE.items() if k not in ("total_cost_usd", "turns")}
    html = body(local_client.get(filled(local_client, usage=tokens_only).path))
    assert f'{NOTE} · <span title="9 tool calls">124,596 tokens in, 3,073 out</span>. Check' in html
    assert "$" not in html.split(NOTE)[1].split("Check every")[0]
    html = body(local_client.get(filled(local_client, usage={"tool_calls": 3}).path))
    assert f"{NOTE}. Check every value before you start." in html


def test_a_failed_one_that_spent_tokens_says_so_beside_the_failure(local_client):
    autofill = filled(
        local_client,
        status=FAILED,
        values={},
        reasons={},
        error="It used its 40 turns.",
        usage=USAGE,
    )
    html = body(local_client.get(autofill.path))
    assert (
        "<strong>Autofill failed.</strong> It used its 40 turns. "
        '<span class="autofill-spent" title="11 turns, 9 tool calls">'
        "124,596 tokens in, 3,073 out · $0.26</span></div>"
    ) in html
    bare = body(local_client.get(filled(local_client, status=FAILED, error="No.").path))
    assert "autofill-spent" not in bare and "tokens in" not in bare


def test_a_value_the_form_dropped_says_so_under_its_field(local_client):
    from autofill import answer
    from registry import get_registry

    given = recorded_answer()
    given["inputs"]["agent_minutes"] = "90"  # not a choice
    strategy = get_registry().project("trio").strategy("simulator")
    values, reasons = answer.check(strategy, "jwoglom/TandemKit", "other", given)
    autofill = filled(local_client, values=values, reasons=reasons)
    card = form_card(body(local_client.get(autofill.path)))
    assert re.search(r'name="f_agent_minutes" value="30"[^>]* checked', card)  # the default
    assert (
        "Dropped (Select a valid choice. 90 is not one of the available choices): "
        "the default is filled in instead."
    ) in card


def test_when_the_pull_request_moved_on_it_says_so_and_offers_another(local_client, monkeypatch):
    autofill = filled(local_client)
    from pulls.models import PullRequest

    github_says(monkeypatch, "jwoglom/TandemKit", 9004, head_sha="e" * 40)  # a push
    PullRequest.objects.update(seen_at=timezone.now() - timedelta(hours=1))  # read it again
    html = body(local_client.get(autofill.path))
    # the autofill's commit is still one of the pull request's, and links to its page here; the
    # invented head is not among the fixtures' commits, so it goes to GitHub's page of it
    assert f"Filled by claude-opus-5-5 from {head_link()}." in html
    new = "e" * 40
    assert (
        "The pull request has new commits since (now "
        f'<a class="sha mono" href="https://github.com/jwoglom/TandemKit/commit/{new}" '
        f'title="{new}" target="_blank" rel="noopener noreferrer">eeeeeee</a>).'
    ) in html
    again = html.split("has new commits since")[1].split("</div>")[0]
    assert 'action="/pr/jwoglom/TandemKit/9004/testing/autofill/"' in again
    assert ">Autofill again</button>" in again and 'class="linkbtn"' in again
    assert "strategy-form" in html  # the values are still there to use


def test_a_failed_one_says_why_and_offers_both_ways_on(local_client):
    autofill = filled(
        local_client, status=FAILED, values={}, reasons={}, error="It used its 40 turns."
    )
    html = body(local_client.get(autofill.path))
    assert "<strong>Autofill failed.</strong> It used its 40 turns." in html
    assert ">Autofill again</button>" in html
    assert (
        f'<a class="btn quiet" href="{MANUAL.replace("&", "&amp;")}">Fill in manually</a>' in html
    )
    assert "strategy-form" not in html and '<meta http-equiv="refresh"' not in html


def test_only_the_person_who_asked_sees_it(local_client):
    autofill = filled(local_client)
    switch(local_client, "sample-contributor")
    assert local_client.get(autofill.path).status_code == 404
    switch(local_client, "example-dev")
    assert local_client.get(autofill.path).status_code == 200
    # under another pull request's address it is not found either
    assert (
        local_client.get(f"/pr/nightscout/Trio/9001/testing/autofill/{autofill.pk}/").status_code
        == 404
    )
    assert local_client.get(f"{PR}testing/autofill/99999/").status_code == 404


def test_one_whose_process_is_gone_fails_when_its_page_is_viewed(local_client, monkeypatch):
    autofill = filled(local_client, status=RUNNING, pid=99, host=socket.gethostname(), attempts=2)
    monkeypatch.setattr(runner, "_alive", lambda pid: False)
    html = body(local_client.get(autofill.path))
    assert "<strong>Autofill failed.</strong> It stopped before it finished." in html
    autofill.refresh_from_db()
    assert autofill.status == FAILED and autofill.finished_at


def test_one_past_its_time_fails_when_viewed(local_client):
    autofill = filled(local_client, status=RUNNING)
    Autofill.objects.filter(pk=autofill.pk).update(
        created_at=timezone.now() - timedelta(minutes=15)
    )
    assert "It stopped before it finished." in body(local_client.get(autofill.path))


def test_one_that_waits_for_a_worker_says_so(local_client):
    autofill = filled(local_client, status=QUEUED)
    assert "Waiting to start" in body(local_client.get(autofill.path))
    Autofill.objects.filter(pk=autofill.pk).update(
        lease_until=timezone.now() + timedelta(seconds=90)
    )
    assert "Starting…" in body(local_client.get(autofill.path))


# ---------------------------------------------------------------- offline, end to end


def test_offline_the_stand_in_fills_the_form_from_the_button_to_the_confirm_page(
    local_client, inline
):
    page = ask(local_client)["Location"]
    html = body(local_client.get(page))
    assert "Filled by the offline stand-in from" in html
    card = form_card(html)
    assert "Settings screen: show time of last pump contact" in card  # in its canned steps
    assert "Must reach:" in card
    assert "Invented offline from the title: no code was read." in card
    assert "Left at the default (offline stand-in)." in card
    autofill = the_one()
    assert autofill.status == SUCCEEDED and autofill.cost_usd > 0
    assert re.search(
        r'from <a class="sha mono" href="[^"]+/commits/[0-9a-f]{40}/\?project=trio" '
        r'title="[0-9a-f]{40}">[0-9a-f]{7}</a> · <span title="5 turns, 4 tool calls">'
        r"[\d,]+ tokens in, [\d,]+ out · \$\d+\.\d\d</span>\. Check every value",
        html,
    )
    response = post(
        local_client,
        PR + "test/",
        **TRIO,
        runner="actions",
        f_agent_instructions=autofill.values["agent_instructions"],
    )
    assert "Start this test?" in body(response) and "Must reach:" in body(response)
