"""Repositories are shown by their name ("TandemKit"), the full name on hover. The owner stays in
the data and the URLs, and is shown where it is the information: a fork, an access rule, and two
repositories that share a name."""

import re

from django.template import Context, Template
from django.utils import timezone

from registry import repo_names
from registry.describe import Part, applies_to_words
from registry.testing import CONNECTIONS
from tests.follow_helpers import make_pull, scripted
from tests.follow_helpers import make_run as saved_run
from tests.pulls_helpers import (
    WITH_ALL_STRATEGIES,
    body,
    gateway_from,
    github_says,
    shipped_data,
)

# ---------------------------------------------------------------- the helper and the filter


def make_run(*args, **kwargs):
    kwargs.setdefault("synced_at", timezone.now())
    return saved_run(*args, **kwargs)


def render(source: str, **context) -> str:
    return Template("{% load repo_tags %}" + source).render(Context(context))


def test_the_filter_shows_the_name_without_the_owner():
    assert render("{{ repo|repo_name }}", repo="example-org/Kit") == "Kit"
    assert render("{{ repo|repo_name }}", repo="Kit") == "Kit"  # nothing to take off
    assert render("{{ repo|repo_name }}", repo="") == ""
    assert render("{{ repo|repo_name }}", repo=None) == ""
    # what it returns is escaped like any text
    assert render("{{ repo|repo_name }}", repo="o/<b>") == "&lt;b&gt;"


def test_the_filter_gives_the_full_name_for_a_name_the_page_uses_twice():
    clash = repo_names.clashing(["example-org/Kit", "example-dev/Kit", "example-org/Other"])
    assert clash == {"kit"}
    assert render("{{ repo|repo_name:clash }}", repo="example-dev/Kit", clash=clash) == (
        "example-dev/Kit"
    )
    assert render("{{ repo|repo_name:clash }}", repo="example-org/Other", clash=clash) == "Other"


def test_the_same_repository_twice_is_not_a_clash_and_case_does_not_matter():
    assert repo_names.clashing(["example-org/Kit", "example-org/Kit", "EXAMPLE-ORG/kit"]) == set()
    assert repo_names.clashing(["example-org/Kit", "example-dev/KIT"]) == {"kit"}
    assert repo_names.clashing([]) == set()


def test_the_label_names_the_repository_and_titles_it_with_the_full_name():
    html = render("{% repo_label repo %}", repo="example-org/Kit")
    assert html == '<span title="example-org/Kit">Kit</span>'
    assert render("{% repo_label repo %}", repo="") == ""
    # the title is escaped, so a hostile name cannot break out of the attribute
    hostile = render("{% repo_label repo %}", repo='o/"><script>')
    assert "<script>" not in hostile and 'title="o/&quot;&gt;&lt;script&gt;"' in hostile


def test_the_label_reads_the_pages_clash_from_the_context():
    clash = repo_names.clashing(["example-org/Kit", "example-dev/Kit"])
    html = render("{% repo_label repo %}", repo="example-dev/Kit", repo_clash=clash)
    assert html == '<span title="example-dev/Kit">example-dev/Kit</span>'
    explicit = render("{% repo_label repo clash=none %}", repo="example-dev/Kit", none=())
    assert explicit == '<span title="example-dev/Kit">Kit</span>'


def test_a_fork_says_whose_fork_it_is():
    assert repo_names.fork_phrase("example-dev/Kit") == "example-dev's fork"
    assert repo_names.fork_phrase("example-dev/Kit", "example-org/Kit") == "example-dev's fork"
    renamed = repo_names.fork_phrase("example-dev/my-kit", "example-org/Kit")
    assert renamed == "example-dev's fork (my-kit)"
    html = render("{% fork_label fork parent %}", fork="example-dev/Kit", parent="example-org/Kit")
    assert html == '<span title="example-dev/Kit">example-dev&#x27;s fork</span>'


def test_where_the_code_comes_from_is_a_name_or_whose_fork():
    own = render("{% head_label head base %}", head="example-org/Kit", base="example-org/kit")
    assert own == '<span title="example-org/Kit">Kit</span>'
    fork = render("{% head_label head base %}", head="example-dev/Kit", base="example-org/Kit")
    assert fork == '<span title="example-dev/Kit">example-dev&#x27;s fork</span>'
    assert render("{% head_label head base %}", head="", base="example-org/Kit") == ""


def test_a_sentence_about_where_a_strategy_applies_keeps_the_full_names_for_the_page():
    class Scope:
        only_repos = ("example-org/a", "example-org/b")
        only_roles = ("other",)

    class Where:
        name = "Demo"
        root = "example-org/demo"

    words = applies_to_words(Where, Scope)
    assert words[0] == Part("Only ")
    assert [p.repo for p in words if p.repo] == ["example-org/a", "example-org/b"]
    assert "".join(p.repo or p.text for p in words).endswith("the main one")


# ---------------------------------------------------------------- pages: the owner is gone


def test_lists_name_repositories_without_their_owner(local_client):
    html = body(local_client.get("/"))
    row = html[html.index('class="prrow"') :]
    assert '<span class="mono"><span title="nightscout/Trio">Trio</span></span>' in row
    # the owner is on hover (titles) and in the links, not in the words
    assert not re.search(r">[^<]*nightscout/Trio[^<]*<", html)
    # the Repository filter lists names, its values are still the full names
    assert (
        '<option value="nightscout/Trio" title="nightscout/Trio">Trio</option>' in html
        and '<option value="jwoglom/TandemKit" title="jwoglom/TandemKit">TandemKit</option>' in html
    )


def test_a_pull_request_page_names_its_repository_by_name(local_client):
    html = body(local_client.get("/pr/jwoglom/TandemKit/9004/?project=trio"))
    assert '<span class="mono"><span title="jwoglom/TandemKit">TandemKit</span></span>' in html
    assert not re.search(r">[^<]*jwoglom/TandemKit[^<]*<", html)


def test_a_run_page_the_runs_list_and_the_confirm_page_name_it_by_name(local_client):
    from tests.test_runs_flow import ask

    confirm = body(ask(local_client))
    assert '&larr; <span title="jwoglom/TandemKit">TandemKit</span> #9004' in confirm
    assert not re.search(r">[^<]*jwoglom/TandemKit[^<]*<", confirm)


def test_a_run_page_and_its_title_name_the_repository_by_name(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    with scripted():
        run = make_run(user, make_pull("example-org/Kit", 7), synced_at=timezone.now())
        html = body(client.get(f"/runs/{run.pk}/"))
    assert "<title>Test of Kit #7 " in html
    assert '<span title="example-org/Kit">Kit</span>' in html.split("</h1>")[0]
    assert not re.search(r">[^<]*example-org/Kit[^<]*<", html)


# ---------------------------------------------------------------- pages: the owner stays


def test_a_fork_is_shown_with_whose_it_is(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(local_client.get("/pr/example-dev/nocturne/3/?project=nocturne"))
    head = html[html.index('class="facts pr-pin-facts"') :].split("</div>")[0]
    assert '<span title="example-dev/nocturne">nocturne</span>' in head
    assert '<span class="tag"><span title="example-dev/nocturne">example-dev&#x27;s fork' in head
    # it is a name and a fork, not "example-dev/nocturne" in words
    assert "example-dev/nocturne<" not in head


def test_a_list_row_in_a_fork_says_whose_fork(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(local_client.get("/mine/"))
    row = html[html.index('class="prrow"') :].split('class="prrow-reviews"')[0]
    assert re.search(
        r'<span class="tag"><span title="example-dev/\w+">example-dev&#x27;s fork', row
    )


def test_a_search_result_in_a_fork_says_whose_fork(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    local_client.get("/mine/")  # reads the forks' pull requests, which search then finds
    html = body(local_client.get("/search/?q=bolus+sheet"))
    assert "example-dev&#x27;s fork</span>" in html


def test_code_from_a_fork_names_the_owner_on_the_confirm_page(local_client, monkeypatch):
    from tests.test_runs_flow import ask

    github_says(monkeypatch, "jwoglom/TandemKit", 9004, head_repo="example-dev/TandemKit")
    html = body(ask(local_client))
    assert '<span title="example-dev/TandemKit">example-dev&#x27;s fork</span>' in html
    # the pull request itself is still named by name
    assert '<span title="jwoglom/TandemKit">TandemKit</span> #9004' in html


def test_access_rules_keep_the_owner_where_the_person_needs_to_know_exactly_where(local_client):
    html = body(local_client.get("/strategies/"))
    assert 'People with write access to <span class="mono">LoopKit/LoopWorkspace</span>' in html
    assert 'Members of the team <span class="mono">nightscout/trio-codeowners</span>' in html
    # while the same repository, listed as the project's, is shown by name
    assert '<span class="mono"><span title="LoopKit/LoopWorkspace">LoopWorkspace</span></span>' in (
        html
    )


def test_the_sentences_about_access_keep_the_full_name(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(local_client.get("/pr/example-dev/nocturne/3/testing/?project=nocturne"))
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in html


# ---------------------------------------------------------------- pages: the same name twice

SHARED = (
    CONNECTIONS
    + """
[projects.shared]
name = "Shared"
access = [{ team = "nightscout/trio-codeowners" }]
root = "example-org/shared"
extra_repos = ["example-two/shared", "example-org/alone"]
base_branch = "main"
discover = "none"
"""
)


def shared_data() -> dict:
    data = shipped_data()
    data["public_repos"] += ["example-org/shared", "example-two/shared", "example-org/alone"]
    data["pulls"] += [
        {"repo": "example-org/shared", "number": 1, "title": "First change", "author": "x"},
        {"repo": "example-two/shared", "number": 2, "title": "Second change", "author": "y"},
        {"repo": "example-org/alone", "number": 3, "title": "Third change", "author": "z"},
    ]
    return data


def test_two_repositories_with_one_name_are_told_apart_by_their_owner(
    local_client, use_registry, use_gateway
):
    use_gateway(gateway_from(shared_data()))
    use_registry(SHARED)
    html = body(local_client.get("/p/shared/"))
    assert '<span title="example-org/shared">example-org/shared</span>' in html
    assert '<span title="example-two/shared">example-two/shared</span>' in html
    # one with a name of its own stays a name
    assert '<span title="example-org/alone">alone</span>' in html
    # the filter too
    assert '<option value="example-two/shared" title="example-two/shared">' in html
    assert ">example-two/shared</option>" in html and ">alone</option>" in html


def test_the_strategies_page_tells_same_named_repositories_apart(
    local_client, use_registry, use_gateway
):
    use_gateway(gateway_from(shared_data()))
    use_registry(SHARED)
    html = body(local_client.get("/strategies/"))
    shared = html.split(">Shared</h2>")[1]
    assert '<span title="example-org/shared">example-org/shared</span>' in shared
    assert '<span title="example-two/shared">example-two/shared</span>' in shared
    assert '<span title="example-org/alone">alone</span>' in shared


def test_a_name_used_once_on_the_page_is_not_given_its_owner(
    local_client, use_registry, use_gateway
):
    use_gateway(gateway_from(shared_data()))
    use_registry(SHARED)
    # a page about one repository, though another with the same name exists elsewhere
    html = body(local_client.get("/pr/example-two/shared/2/"))
    assert '<span class="mono"><span title="example-two/shared">shared</span></span>' in html


def test_the_runs_list_names_repositories_and_tells_same_named_ones_apart(
    client, gateway, django_user_model
):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    now = timezone.now()
    with scripted():
        make_run(user, make_pull("example-org/Kit", 1), synced_at=now)
        make_run(user, make_pull("example-org/Other", 2), synced_at=now)
        names = body(client.get("/runs/"))
        assert '<span title="example-org/Kit">Kit</span> #1' in names
        assert '<span title="example-org/Other">Other</span> #2' in names
        make_run(user, make_pull("example-dev/Kit", 3), synced_at=now)
        both = body(client.get("/runs/"))
    assert '<span title="example-org/Kit">example-org/Kit</span> #1' in both
    assert '<span title="example-dev/Kit">example-dev/Kit</span> #3' in both
    assert '<span title="example-org/Other">Other</span> #2' in both


# ---------------------------------------------------------------- nothing about addresses changed


def test_urls_forms_and_searches_are_untouched(local_client):
    home = body(local_client.get("/"))
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in home
    assert '<option value="jwoglom/TandemKit"' in home  # the filter still sends the full name
    assert local_client.get("/?repo=jwoglom/TandemKit").status_code == 200

    page = body(local_client.get("/pr/jwoglom/TandemKit/9004/?project=trio"))
    assert 'href="/pr/jwoglom/TandemKit/9004/testing/?project=trio"' in page
    assert 'href="/pr/jwoglom/TandemKit/9004/files/?project=trio"' in page
    # links to GitHub keep their real addresses
    assert 'href="https://github.com/jwoglom/TandemKit/pull/9004"' in page

    # the search still takes owner/repo#N, repo#N and a link
    full = local_client.get("/search/?q=jwoglom/TandemKit%239004")
    assert full.status_code == 302 and full["Location"] == "/pr/jwoglom/TandemKit/9004/"
    short = local_client.get("/search/?q=TandemKit%239004")
    assert short.status_code == 302 and short["Location"] == "/pr/jwoglom/TandemKit/9004/"
    link = local_client.get("/search/?q=https://github.com/jwoglom/TandemKit/pull/9004")
    assert link.status_code == 302 and link["Location"] == "/pr/jwoglom/TandemKit/9004/"
    assert 'placeholder="Search: repo#PR or GitHub link"' in home


def test_the_confirm_form_posts_to_the_same_addresses(local_client):
    from tests.test_runs_flow import ask

    html = body(ask(local_client))
    assert 'action="/pr/jwoglom/TandemKit/9004/test/start/"' in html
    assert 'href="/pr/jwoglom/TandemKit/9004/testing/"' in html
