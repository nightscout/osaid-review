"""The gate: sign-in, the access check, the refusal and outage pages (plan 6.3, requirement 1)."""

import pytest
from django.urls import NoReverseMatch, reverse

from github.fixtures import Identity, outage_active
from registry.testing import CONNECTIONS
from tests.conftest import make_gateway

TRIO_TEAM = "nightscout/trio-codeowners"
SWITCH = "/accounts/local/switch/"
OUTAGE = "/accounts/local/outage/"
DENIED = "Access denied. osaid-review is limited to developers of its projects."
UNAVAILABLE = "Could not verify your access with GitHub. Try again later."


@pytest.fixture
def clock(monkeypatch):
    """A clock for the access check that only moves when told: `clock.advance(seconds)`."""

    class Clock:
        t = 1_000_000.0

        def advance(self, seconds):
            self.t += seconds

    clock = Clock()
    monkeypatch.setattr("accounts.access.now", lambda: clock.t)
    return clock


class Counting:
    """Wraps a gateway and counts the access questions asked of it."""

    def __init__(self, inner):
        self.inner = inner
        self.count = 0

    def __getattr__(self, name):
        attribute = getattr(self.inner, name)
        if name in ("team_membership", "repo_permission"):

            def counted(*args, **kwargs):
                self.count += 1
                return attribute(*args, **kwargs)

            return counted
        return attribute


def post(client, path, **data):
    client.get("/")  # makes sure the CSRF cookie exists
    data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
    return client.post(path, data)


def switch(client, login):
    return post(client, SWITCH, login=login, next="/")


def body(response) -> str:
    return response.content.decode()


# ---------------------------------------------------------------- sign in


def test_an_unauthenticated_address_lands_on_sign_in_then_returns(client):
    response = client.get("/strategies/?x=1")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=%2Fstrategies%2F%3Fx%3D1"


def test_the_sign_in_page(client, db, gateway):
    page = body(client.get("/accounts/login/"))
    assert '<h1 id="sign-in-title">osaid-review</h1>' in page
    assert (
        "Manage code reviews and agentic tests of pull requests for open-source AID projects."
        in page
    )
    assert "Rockit" not in page  # no project is named here
    assert "Sign in with GitHub" in page
    assert '<form method="post" action="/accounts/github/login/">' in page
    assert 'name="csrfmiddlewaretoken"' in page
    assert '<button type="submit" class="btn">Sign in with GitHub</button>' in page
    assert 'class="app-nav"' not in page  # no navigation on this page


def test_the_sign_in_page_names_no_project(client, db, gateway, use_registry):
    roots = ["nightscout/Trio", "LoopKit/LoopWorkspace"]  # public, so shown to anyone
    use_registry(
        CONNECTIONS
        + "".join(
            f'\n[projects.p{i}]\nname = "{name}"\naccess = []\nroot = "{roots[i]}"\n'
            'base_branch = "main"\ndiscover = "none"\n'
            for i, name in enumerate(["One <b>", "Two"])
        )
    )
    page = body(client.get("/accounts/login/"))
    assert "One &lt;b&gt;" not in page and "<b>" not in page and "Two" not in page
    assert "for open-source AID projects." in page


def test_a_signed_in_person_is_sent_on_from_the_sign_in_page(client, django_user_model, gateway):
    client.force_login(django_user_model.objects.create_user("someone"))
    assert client.get("/accounts/login/?next=/runs/")["Location"] == "/runs/"
    assert client.get("/accounts/login/?next=https://example.org/")["Location"] == "/"


# ---------------------------------------------------------------- the gate covers everything


@pytest.mark.parametrize("path", ["/", "/strategies/", "/runs/", "/mine/", "/p/trio/", "/nothing/"])
def test_every_other_path_needs_a_session(client, path):
    response = client.get(path)
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/")
    assert client.post(path).status_code == 302


def test_healthz_and_static_files_stay_open(client, db):
    assert client.get("/healthz").status_code == 200
    # Nothing serves static files in the tests, but the gate does not stand in the way
    assert client.get("/static/css/app.css").status_code != 302
    assert client.get("/accounts/login/").status_code == 200


# ---------------------------------------------------------------- refusal


def test_someone_who_passes_nothing_is_signed_out_and_refused(
    client, django_user_model, use_gateway
):
    use_gateway(make_gateway())
    client.force_login(django_user_model.objects.create_user("someone"))
    response = client.get("/")
    assert response.status_code == 403
    page = body(response)
    assert DENIED in page
    assert "Signed in as" not in page and "Sign out" not in page
    assert 'class="app-nav"' not in page
    # Signed out: the next click goes to sign-in
    assert client.get("/").status_code == 302


def test_locally_the_refusal_keeps_the_selected_user_so_the_switcher_still_works(local_client):
    switch(local_client, "no-access-example")
    response = local_client.get("/")
    assert response.status_code == 403
    page = body(response)
    assert DENIED in page
    assert "Signed in as no-access-example" in page
    assert 'id="local-login"' in page  # the footer switcher is still there
    assert local_client.get("/runs/").status_code == 403  # it persists
    switch(local_client, "example-dev")
    assert local_client.get("/").status_code == 200


def test_access_is_read_from_the_gateway_for_the_signed_in_person(local_client):
    for login, status in (
        ("example-dev", 200),
        ("another-example", 200),  # passes the project that has no strategy
        ("sample-contributor", 200),
        ("no-access-example", 403),
    ):
        switch(local_client, login)
        assert local_client.get("/").status_code == status, login


# ---------------------------------------------------------------- the access check over time


def housekeeping_reads_access_again():
    from accounts import access

    return access.refresh_everyone()


def saved_answers(login="example-dev", kind="browser"):
    from housekeeping.models import AccessDecision

    return AccessDecision.objects.get(login=login, kind=kind)


def test_access_lost_mid_session_ends_in_403_at_the_next_housekeeping_run(
    local_client, use_gateway, clock
):
    gw = use_gateway(make_gateway(**{"example-dev": Identity(teams={TRIO_TEAM})}))
    assert local_client.get("/").status_code == 200
    gw.identities["example-dev"].teams.clear()  # GitHub now says no

    clock.advance(6 * 3600)
    assert local_client.get("/").status_code == 200  # pages only read the saved answers
    assert "1 people checked" in housekeeping_reads_access_again()
    response = local_client.get("/")
    assert response.status_code == 403
    assert DENIED in body(response)


def test_access_gained_mid_session_shows_up_after_ten_minutes(local_client, use_gateway, clock):
    gw = use_gateway(make_gateway(**{"example-dev": Identity()}))
    assert local_client.get("/").status_code == 403
    gw.identities["example-dev"].teams.add(TRIO_TEAM)
    assert local_client.get("/").status_code == 403
    clock.advance(601)
    assert local_client.get("/").status_code == 200


def test_once_saved_no_page_asks_github_about_access(local_client, use_gateway, clock, monkeypatch):
    # the sign-in's own check of private repositories (accounts.repo_readers) is not the gate's
    monkeypatch.setattr("accounts.repo_readers.refresh", lambda *args, **kwargs: (0, 0))
    counted = use_gateway(Counting(make_gateway(**{"example-dev": Identity(teams={TRIO_TEAM})})))
    local_client.get("/")
    asked = counted.count
    assert asked > 0
    for _ in range(5):
        clock.advance(3600)
        assert local_client.get("/strategies/").status_code == 200
    assert counted.count == asked
    housekeeping_reads_access_again()  # the one place it is read again
    assert counted.count == 2 * asked


def test_someone_refused_everywhere_is_asked_about_again_after_the_recheck_interval(
    local_client, use_gateway, clock, settings, monkeypatch
):
    monkeypatch.setattr("accounts.repo_readers.refresh", lambda *args, **kwargs: (0, 0))
    settings.ACCESS_RECHECK_SECONDS = 30
    counted = use_gateway(Counting(make_gateway(**{"example-dev": Identity()})))
    assert local_client.get("/").status_code == 403
    asked = counted.count
    switch(local_client, "example-dev")
    assert local_client.get("/").status_code == 403
    assert counted.count == asked  # within the interval: the saved refusal
    clock.advance(31)
    local_client.get("/")
    assert counted.count == 2 * asked


def test_a_different_person_is_never_served_the_last_ones_answers(local_client, use_gateway, clock):
    use_gateway(make_gateway(**{"example-dev": Identity(teams={TRIO_TEAM})}))
    assert local_client.get("/").status_code == 200
    assert switch(local_client, "no-access-example").status_code == 302
    assert local_client.get("/").status_code == 403  # within ten minutes, and still refused


def test_the_answers_are_saved_with_the_time_and_nothing_in_the_session(local_client, clock):
    local_client.get("/")
    row = saved_answers()
    assert row.checked_at.timestamp() == clock.t
    assert row.decisions["trio"]["allowed"] is True
    assert row.decisions["loop"] == {
        "allowed": False,
        "reason": "Starting Loop tests needs write access to LoopKit/LoopWorkspace.",
        "cannot_check": False,
        "involved": False,
        "granted": False,
        "sign_in": False,
    }
    assert "token" not in str(row.decisions).lower()
    assert "access" not in local_client.session


# ---------------------------------------------------------------- GitHub down


def test_with_github_down_nobody_is_let_in_on_a_first_check(client, django_user_model, use_gateway):
    from github.fixtures import simulate_outage

    use_gateway(make_gateway(someone=Identity(teams={TRIO_TEAM})))
    client.force_login(django_user_model.objects.create_user("someone"))
    simulate_outage(True)
    response = client.get("/")
    assert response.status_code == 503
    assert UNAVAILABLE in body(response)
    from housekeeping.models import AccessDecision

    assert not AccessDecision.objects.exists()  # nothing was saved
    simulate_outage(False)
    assert client.get("/").status_code == 200


def test_an_outage_removes_nobody_and_ends_cleanly(local_client, use_gateway, clock):
    from github.fixtures import simulate_outage

    gw = use_gateway(make_gateway(**{"example-dev": Identity(teams={TRIO_TEAM})}))
    assert local_client.get("/").status_code == 200
    before = saved_answers().decisions

    clock.advance(6 * 3600)
    simulate_outage(True)
    assert "1 not reached" in housekeeping_reads_access_again()
    assert saved_answers().decisions == before  # what they had is kept
    assert local_client.get("/strategies/").status_code == 200  # and no page asks GitHub

    simulate_outage(False)
    housekeeping_reads_access_again()
    assert saved_answers().checked_at.timestamp() == clock.t
    # Back to normal means an ordinary answer, including a "no"
    gw.identities["example-dev"].teams.clear()
    housekeeping_reads_access_again()
    assert local_client.get("/").status_code == 403


def test_an_outage_on_a_check_that_is_due_shows_the_outage_page_and_keeps_the_answers(
    local_client, use_gateway, clock
):
    from github.fixtures import simulate_outage

    use_gateway(make_gateway(**{"example-dev": Identity()}))
    assert local_client.get("/").status_code == 403
    before = saved_answers().decisions
    switch(local_client, "example-dev")
    clock.advance(601)
    simulate_outage(True)
    response = local_client.get("/")
    assert response.status_code == 503
    assert UNAVAILABLE in body(response)
    assert saved_answers().decisions == before


def test_the_503_page_has_no_navigation_and_stays_in_local_mode_for_the_footer(local_client):
    from github.fixtures import simulate_outage

    local_client.get("/")
    simulate_outage(True)
    post(local_client, SWITCH, login="sample-contributor", next="/")
    page = body(local_client.get("/"))
    assert UNAVAILABLE in page
    assert "End simulated GitHub outage" in page
    assert 'class="app-nav"' not in page


# ---------------------------------------------------------------- the simulated outage control


def test_the_outage_control_turns_the_outage_on_and_off(local_client):
    assert local_client.get("/").status_code == 200
    assert "Simulate GitHub outage" in body(local_client.get("/"))

    response = post(local_client, OUTAGE, state="on", next="/runs/")
    assert response.status_code == 302
    assert response["Location"] == "/runs/"
    assert outage_active()
    # Access was checked moments ago, so pages still open and show what they saved
    page = local_client.get("/runs/")
    assert page.status_code == 200
    assert "End simulated GitHub outage" in body(page)
    assert "Re-check my access now" in body(page)

    # Re-checking asks GitHub again, so the access outage page is seen at once
    post(local_client, OUTAGE, state="on", recheck="1", next="/runs/")
    page = local_client.get("/runs/")
    assert page.status_code == 503

    post(local_client, OUTAGE, state="off", next="/")
    assert not outage_active()
    assert local_client.get("/").status_code == 200


def test_the_outage_control_is_post_only_and_needs_csrf(local_client):
    local_client.get("/")
    assert local_client.get(OUTAGE, {"state": "on"}).status_code == 405
    assert local_client.post(OUTAGE, {"state": "on"}).status_code == 403
    assert not outage_active()


def test_the_outage_control_does_not_redirect_off_site(local_client):
    response = post(local_client, OUTAGE, state="on", next="https://example.org/")
    assert response["Location"] == "/"


def test_the_outage_control_exists_only_in_local_mode(client):
    with pytest.raises(NoReverseMatch):
        reverse("local_outage")
    assert client.post(OUTAGE, {"state": "on"}).status_code == 404
    assert not outage_active()


def test_the_footer_has_no_outage_control_outside_local_mode(client, django_user_model, gateway):
    client.force_login(django_user_model.objects.create_user("someone"))
    page = body(client.get("/"))
    assert "GitHub outage" not in page


# ---------------------------------------------------------------- the strategies page and the rules


def test_a_rule_that_cannot_be_checked_is_said_on_the_strategies_page(local_client, use_registry):
    use_registry(
        CONNECTIONS
        + """
[projects.mine]
name = "Mine"
access = [{ team = "nightscout/trio-codeowners" }]
root = "o/mine"
base_branch = "main"
discover = "none"

[projects.elsewhere]
name = "Elsewhere <i>"
access = [{ team = "other-org/reviewers" }]
root = "other-org/app"
base_branch = "main"
discover = "none"
"""
    )
    page = body(local_client.get("/strategies/"))
    assert page.count("The rule cannot be checked") == 1
    assert (
        "The rule for the team other-org/reviewers cannot be checked because osaid-review "
        "is not installed in other-org."
    ) in page
    assert "<i>" not in page


def test_a_person_only_a_cannot_check_rule_could_admit_is_refused(local_client, use_registry):
    use_registry(
        CONNECTIONS
        + """
[projects.elsewhere]
name = "Elsewhere"
access = [{ team = "other-org/reviewers" }]
root = "other-org/app"
base_branch = "main"
discover = "none"
"""
    )
    assert local_client.get("/").status_code == 403
