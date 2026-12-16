import re

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory

from registry.testing import CONNECTIONS
from tests.pulls_helpers import PRIVATE_FORKS_ON, gateway_from, shipped_data

SWITCH = "/accounts/local/switch/"


def switch(client, login):
    client.get("/")
    csrf = client.cookies["csrftoken"].value
    client.post(SWITCH, {"login": login, "next": "/", "csrfmiddlewaretoken": csrf})


def page(client) -> str:
    response = client.get("/strategies/")
    assert response.status_code == 200
    return response.content.decode()


def test_the_shipped_projects_are_described(local_client):
    html = page(local_client)
    for name in ("Trio", "Loop", "Nocturne", "Rockit", "UnifiedAID", "Simulators"):
        assert f">{name}</h2>" in html
    # Rockit: every repository of its organisation, found automatically
    rockit, rest = html.split(">Rockit</h2>")[1].split(">UnifiedAID</h2>")
    unifiedaid, simulators = rest.split(">Simulators</h2>")
    assert (
        "and every other repository of "
        '<span class="mono">Nascence-Biomed</span>, archived ones left out (found automatically)'
    ) in rockit
    assert 'People with write access to <span class="mono">Nascence-Biomed/rockit</span>' in rockit
    # UnifiedAID: the same, for open-source-aid
    assert (
        "and every other repository of "
        '<span class="mono">open-source-aid</span>, archived ones left out (found automatically)'
    ) in unifiedaid
    assert (
        'People with write access to <span class="mono">open-source-aid/guidelines</span>'
        in unifiedaid
    )
    # Simulators: three repositories of three owners, listed by name, none found automatically
    for repo in ("nightscout/ESP-Sim", "jwoglom/faketandem", "LoopKit/pod"):
        assert f'<span title="{repo}">' in simulators
    assert "found automatically" not in simulators
    # Write access to any one of them
    assert (
        'People with write access to <span class="mono">nightscout/ESP-Sim</span>'
        ' or People with write access to <span class="mono">jwoglom/faketandem</span>'
        ' or People with write access to <span class="mono">LoopKit/pod</span>'
    ) in simulators
    assert "<h1>Test strategies</h1>" in html
    assert 'aria-current="page"' in html

    # Trio: a team rule, extra repositories, a strategy
    assert 'Members of the team <span class="mono">nightscout/trio-codeowners</span>' in html
    assert (
        '<span class="mono"><span title="nightscout/Trio">nightscout/Trio</span></span> and the '
        "repositories it includes as submodules (found automatically), plus "
        '<span class="mono"><span title="jwoglom/TandemKit">jwoglom/TandemKit</span></span>'
    ) in html
    assert "Pull requests in forks of these repositories are not offered for testing." in html
    assert "Simulator test" in html
    assert "Usually takes</dt><dd>30 to 90 minutes" in html
    # GitHub queues Actions runs itself: only the personal limit; this computer, one at a time
    assert "<dt>Limits</dt><dd>6 per person every 6 hours</dd>" in html
    assert (
        "<dt>Limits</dt><dd>One at a time on this computer · 6 per person every 6 hours</dd>"
        in html
    )
    assert "at once" not in html
    assert "Every Trio repository" in html
    assert "Gives you</dt><dd>Verdict · summary · report · comment text" in html
    assert "While it runs</dt><dd>Live steps · cancel" in html
    # its three ways to run: Actions, this computer (off: LOCAL_RUNS is off in tests), a command
    assert "Ways to run it" in html
    assert 'This computer <span class="tag tag-off">off on this server</span>' in html
    assert "What you get</dt><dd>A command to run on your own computer." in html
    trio = html.split(">Trio</h2>")[1].split(">Loop</h2>")[0]
    assert "Private repositories its machines can read" not in trio  # none of Trio's needs one
    assert "Self-hosted macOS workers, through jwoglom/trio-test-harness" in html

    # Loop: write access, the same harness in its Loop mode, no forks either
    assert 'People with write access to <span class="mono">LoopKit/LoopWorkspace</span>' in html
    loop = html.split(">Loop</h2>")[1].split(">Nocturne</h2>")[0]
    assert "Simulator test" in loop and "Builds Loop with the pull request" in loop
    assert "Self-hosted macOS workers, through jwoglom/trio-test-harness" in loop
    assert "<dt>Limits</dt><dd>6 per person every 6 hours</dd>" in loop
    assert "One at a time on this computer · 6 per person every 6 hours" in loop
    assert "Pull requests in forks of these repositories are not offered for testing." in loop
    # Nocturne: one repository only
    assert (
        '<dd><span class="mono"><span title="nightscout/nocturne">nightscout/nocturne</span>'
        "</span></dd>" in html
    )
    assert "A fork of this counts as Nocturne." in html
    # Nocturne: the browser test, on GitHub-hosted runners through its harness, nothing private
    nocturne = html.split(">Nocturne</h2>")[1].split(">Rockit</h2>")[0]
    assert "Browser test" in nocturne
    assert "GitHub-hosted Linux runners, through nightscout/nocturne-test-harness" in nocturne
    assert "<dt>Limits</dt><dd>6 per person every 6 hours</dd>" in nocturne
    assert "Private repositories its machines can read" not in nocturne
    # Rockit: the emulator test, on the harness's two workflows, reading its private repositories
    rockit = html.split(">Rockit</h2>")[1].split(">UnifiedAID</h2>")[0]
    assert "Emulator test" in rockit
    assert "through jwoglom/rockit-test-harness" in rockit
    assert "<dt>Limits</dt><dd>6 per person every 6 hours</dd>" in rockit
    assert "Private repositories its machines can read" in rockit
    assert (
        '<span title="Nascence-Biomed/rockit-phone">Nascence-Biomed/rockit-phone</span>' in rockit
    )
    # and PebbleOS's own test, on the harness's PebbleOS workflow, for rockit-pebbleos alone
    assert "PebbleOS test" in rockit
    assert (
        '<span title="Nascence-Biomed/rockit-pebbleos">Nascence-Biomed/rockit-pebbleos</span>'
        in rockit
    )
    # UnifiedAID: Rockit's emulator test, for pump-tandem, which its machines can read
    unifiedaid = html.split(">UnifiedAID</h2>")[1].split(">Simulators</h2>")[0]
    assert "Rockit emulator test" in unifiedaid
    assert "through jwoglom/rockit-test-harness" in unifiedaid
    assert "Private repositories its machines can read" in unifiedaid
    assert (
        '<span title="open-source-aid/pump-tandem">open-source-aid/pump-tandem</span>' in unifiedaid
    )


def test_a_runner_that_can_read_a_private_repository_names_it(local_client, use_registry):
    use_registry(PRIVATE_FORKS_ON)  # Trio's runners name an invented private repository
    html = page(local_client)
    trio = html.split(">Trio</h2>")[1].split(">Loop</h2>")[0]
    assert (
        '<span class="mono"><span title="example-org/private-kit">example-org/private-kit</span>'
        "</span>" in trio
    )
    assert (
        'Private repositories its machines can read</dt><dd><span class="mono">'
        '<span title="example-org/private-kit">example-org/private-kit</span></span></dd>'
    ) in trio
    loop = html.split(">Loop</h2>")[1].split(">Nocturne</h2>")[0]
    assert "Private repositories its machines can read" not in loop


def test_projects_without_a_strategy_say_so(local_client):
    html = page(local_client)
    assert "No test strategy is set up for Nocturne yet." not in html  # it has one
    assert "No test strategy is set up for Rockit yet." not in html  # it has two
    assert "No test strategy is set up for UnifiedAID yet." not in html  # it has one
    assert (
        "No test strategy is set up for Simulators yet. Its pull requests are listed, "
        "and tests cannot be started."
    ) in html
    assert html.count("How a strategy is added ↗") == 1  # Simulators
    assert (
        'href="https://github.com/nightscout/osaid-review/blob/main/docs/adding-a-strategy.md"'
        in html
    )
    assert "No test strategy is set up for Trio" not in html
    assert "No test strategy is set up for Loop" not in html


def test_the_install_link_uses_the_app_slug(local_client, settings):
    assert 'href="https://github.com/apps/osaid-review/installations/new"' in page(local_client)
    settings.GITHUB_APP_SLUG = "my-app"
    settings.DOCS_BASE_URL = "https://example.org/docs"
    html = page(local_client)
    assert 'href="https://github.com/apps/my-app/installations/new"' in html
    assert 'href="https://example.org/docs/adding-a-strategy.md"' in html
    assert html.count("Install on GitHub ↗") == 6
    assert html.count("Listed once osaid-review is installed on them.") == 6


def badges(html: str) -> list[str]:
    return re.findall(r'<span class="tag">([^<]*)</span>', html)


def test_the_badges_follow_the_signed_in_local_user(local_client):
    # example-dev: in the Trio team, only read on Nocturne's repository
    # (no local user has write access to Rockit's, UnifiedAID's or Simulators' repository, so
    # they are View only for each)
    view, start = "View only", "You can start tests"
    assert badges(page(local_client)) == [start, view, view, view, view, view]
    # The other two cannot read Rockit's private repositories, so Rockit is not on the page
    switch(local_client, "another-example")  # write on the Loop repository only
    assert badges(page(local_client)) == [view, start, view, view, view]
    switch(local_client, "sample-contributor")  # the Trio team, write on Nocturne
    assert badges(page(local_client)) == [start, view, start, view, view]


def test_each_project_says_why(local_client):
    html = page(local_client)
    assert "You are in nightscout/trio-codeowners." in html
    assert "Starting Loop tests needs write access to LoopKit/LoopWorkspace." in html
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in html
    switch(local_client, "sample-contributor")
    assert "You have write access to nightscout/nocturne." in page(local_client)


def test_a_person_who_passes_no_project_gets_no_page(local_client):
    switch(local_client, "no-access-example")
    response = local_client.get("/strategies/")
    assert response.status_code == 403
    assert "Test strategies" not in response.content.decode().split("</header>")[1]


def test_nobody_may_start_tests_without_a_configured_app(client, django_user_model):
    from django.core.exceptions import ImproperlyConfigured

    from accounts.access import start_projects

    request = RequestFactory().get("/strategies/")
    request.user = django_user_model.objects.create_user("someone")
    with pytest.raises(ImproperlyConfigured, match="CONN_NIGHTSCOUT_APP_ID"):
        start_projects(request)


FOURTH = (
    CONNECTIONS
    + """
[projects.fourth]
name = "Fourth <b>"
access = []
root = "example-org/fourth"
base_branch = "main"
discover = "none"

# The signed-in local user must pass some project's rule to see any page
[projects.fifth]
name = "Fifth"
access = [{ team = "nightscout/trio-codeowners" }]
root = "example-org/fifth"
base_branch = "main"
discover = "none"
"""
)


def test_a_fourth_project_appears_by_config_alone(local_client, use_registry, use_gateway):
    """Acceptance test 2: in the project list, the pull request list and /strategies/."""
    data = shipped_data()
    data["public_repos"] += ["example-org/fourth", "example-org/fifth"]
    data["pulls"] += [
        {"repo": "example-org/fourth", "number": 1, "title": "A <b>bold</b> idea", "author": "x"},
        {"repo": "example-org/fifth", "number": 2, "title": "Fifth's change", "author": "y"},
    ]
    use_gateway(gateway_from(data))
    use_registry(FOURTH)
    html = page(local_client)
    assert "Fourth &lt;b&gt;</h2>" in html  # escaped, not interpreted
    assert (
        '<span class="mono"><span title="example-org/fourth">example-org/fourth</span></span>'
        in html
    )
    assert "Nobody: no access rule is set" in html
    assert "No test strategy is set up for Fourth &lt;b&gt; yet." in html
    assert "<b>" not in html

    request = RequestFactory().get("/")
    bar = render_to_string("partials/project_bar.html", request=request)
    assert ">Fourth &lt;b&gt;</a>" in bar
    assert 'href="/p/fourth/"' in bar

    # its pull requests, on / and on its own page, and its pull request page
    home = local_client.get("/").content.decode()
    # Fourth lists nobody (no access rule), so it is not one of their projects: not on the home
    # page, though it has no test either way
    assert "A &lt;b&gt;bold&lt;/b&gt; idea" not in home and "<b>bold</b>" not in home
    own = local_client.get("/p/fourth/").content.decode()  # and listed normally on its own page
    assert (
        '<span class="mono"><span title="example-org/fourth">example-org/fourth</span></span>'
        in own
    )
    assert "A &lt;b&gt;bold&lt;/b&gt; idea" in own and "<b>bold</b>" not in own
    assert "No test set up</span>" in own
    # Fifth they are part of through its team, with or without a test set up
    assert "Fifth&#x27;s change" in home
    detail = local_client.get("/pr/example-org/fourth/1/testing/").content.decode()
    assert "No test is set up for this repository yet." in detail
    assert local_client.get("/p/fourth/").status_code == 200


def test_the_project_bar_lists_every_project_and_marks_the_current_one(db, gateway):
    request = RequestFactory().get("/")
    html = render_to_string("partials/project_bar.html", {"project_bar_current": "loop"}, request)
    assert re.findall(r"<a [^>]*>([^<]*)</a>", html) == [
        "Your projects",
        "All projects",
        "Trio",
        "Loop",
        "Nocturne",
        # Not Rockit: nobody is signed in, and its repositories are private
        "UnifiedAID",
        "Simulators",
    ]
    assert 'href="/p/loop/" class="here" aria-current="page"' in html
    assert html.count('class="here"') == 1
    assert 'href="/">Your projects' in html
    assert 'href="/all/">All projects' in html
