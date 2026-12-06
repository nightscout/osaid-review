"""Repositories are shown by their full name ("owner/name") across the pages, a fork also saying
whose it is. The name is also the element's title, and the addresses are as they were."""

from django.template import Context, Template
from django.utils import timezone

from registry import repo_names
from registry.describe import Part, applies_to_words
from tests.follow_helpers import make_pull, scripted
from tests.follow_helpers import make_run as saved_run
from tests.pulls_helpers import WITH_ALL_STRATEGIES, body, github_says

# ---------------------------------------------------------------- the helper and the tags


def make_run(*args, **kwargs):
    kwargs.setdefault("synced_at", timezone.now())
    return saved_run(*args, **kwargs)


def render(source: str, **context) -> str:
    return Template("{% load repo_tags %}" + source).render(Context(context))


def test_a_repository_is_displayed_by_its_full_name():
    assert repo_names.display("example-org/Kit") == "example-org/Kit"
    assert repo_names.display("") == ""
    assert repo_names.display(None) == ""


def test_the_label_names_the_repository_in_full_and_titles_it_too():
    html = render("{% repo_label repo %}", repo="example-org/Kit")
    assert html == '<span title="example-org/Kit">example-org/Kit</span>'
    assert render("{% repo_label repo %}", repo="") == ""
    # escaped, so a hostile name cannot break out of the attribute or the element
    hostile = render("{% repo_label repo %}", repo='o/"><script>')
    assert "<script>" not in hostile and 'title="o/&quot;&gt;&lt;script&gt;"' in hostile


def test_a_fork_says_whose_fork_it_is():
    assert repo_names.fork_phrase("example-dev/Kit") == "example-dev's fork"
    assert repo_names.fork_phrase("example-dev/Kit", "example-org/Kit") == "example-dev's fork"
    renamed = repo_names.fork_phrase("example-dev/my-kit", "example-org/Kit")
    assert renamed == "example-dev's fork (my-kit)"
    html = render("{% fork_label fork parent %}", fork="example-dev/Kit", parent="example-org/Kit")
    assert html == '<span title="example-dev/Kit">example-dev&#x27;s fork</span>'


def test_where_the_code_comes_from_is_a_full_name_or_whose_fork():
    own = render("{% head_label head base %}", head="example-org/Kit", base="example-org/kit")
    assert own == '<span title="example-org/Kit">example-org/Kit</span>'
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


# ---------------------------------------------------------------- pages: the full name


def test_lists_name_repositories_in_full(local_client):
    html = body(local_client.get("/all/"))
    row = html[html.index('class="prrow"') :]
    assert '<span class="mono"><span title="nightscout/Trio">nightscout/Trio</span></span>' in row
    # the Repository filter too: its words are its values
    assert (
        '<option value="nightscout/Trio" title="nightscout/Trio">nightscout/Trio</option>' in html
        and '<option value="jwoglom/TandemKit" title="jwoglom/TandemKit">jwoglom/TandemKit</option>'
        in html
    )


def test_a_pull_request_page_names_its_repository_in_full(local_client):
    html = body(local_client.get("/pr/jwoglom/TandemKit/9004/?project=trio"))
    assert (
        '<span class="mono"><span title="jwoglom/TandemKit">jwoglom/TandemKit</span></span>' in html
    )


def test_a_run_page_the_runs_list_and_the_confirm_page_name_it_in_full(local_client):
    from tests.test_runs_flow import ask

    confirm = body(ask(local_client))
    assert '&larr; <span title="jwoglom/TandemKit">jwoglom/TandemKit</span> #9004' in confirm


def test_a_run_page_and_its_title_name_the_repository_in_full(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    with scripted():
        run = make_run(user, make_pull("example-org/Kit", 7), synced_at=timezone.now())
        html = body(client.get(f"/runs/{run.pk}/"))
    assert "<title>Test of example-org/Kit #7 " in html
    assert '<span title="example-org/Kit">example-org/Kit</span>' in html.split("</h1>")[0]


def test_the_runs_list_names_repositories_in_full(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    now = timezone.now()
    with scripted():
        make_run(user, make_pull("example-org/Kit", 1), synced_at=now)
        make_run(user, make_pull("example-dev/Kit", 3), synced_at=now)
        html = body(client.get("/runs/"))
    assert '<span title="example-org/Kit">example-org/Kit</span> #1' in html
    assert '<span title="example-dev/Kit">example-dev/Kit</span> #3' in html


def test_a_fork_is_shown_with_whose_it_is(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(local_client.get("/pr/example-dev/nocturne/3/?project=nocturne"))
    head = html[html.index('class="facts pr-pin-facts"') :].split("</div>")[0]
    assert '<span class="tag"><span title="example-dev/nocturne">example-dev&#x27;s fork' in head


def test_a_search_result_in_a_fork_says_whose_fork(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    # opened by its link, which saves it, and then found by its words
    opened = local_client.get("/search/", {"q": "https://github.com/example-dev/Trio/pull/12"})
    assert opened["Location"] == "/pr/example-dev/Trio/12/"
    html = body(local_client.get("/search/?q=bolus+sheet"))
    assert "example-dev&#x27;s fork</span>" in html


def test_code_from_a_fork_names_the_owner_on_the_confirm_page(local_client, monkeypatch):
    from tests.test_runs_flow import ask

    github_says(monkeypatch, "jwoglom/TandemKit", 9004, head_repo="example-dev/TandemKit")
    html = body(ask(local_client))
    assert '<span title="example-dev/TandemKit">example-dev&#x27;s fork</span>' in html
    # the pull request itself is named in full as well
    assert '<span title="jwoglom/TandemKit">jwoglom/TandemKit</span> #9004' in html


def test_access_rules_and_the_projects_repositories_are_named_the_same_way(local_client):
    html = body(local_client.get("/strategies/"))
    assert 'People with write access to <span class="mono">LoopKit/LoopWorkspace</span>' in html
    assert 'Members of the team <span class="mono">nightscout/trio-codeowners</span>' in html
    assert (
        '<span class="mono"><span title="LoopKit/LoopWorkspace">LoopKit/LoopWorkspace</span></span>'
        in html
    )


def test_the_sentences_about_access_keep_the_full_name(local_client, use_registry):
    use_registry(WITH_ALL_STRATEGIES)
    html = body(local_client.get("/pr/example-dev/nocturne/3/testing/?project=nocturne"))
    assert "Starting Nocturne tests needs write access to nightscout/nocturne." in html


# ---------------------------------------------------------------- nothing about addresses changed


def test_urls_forms_and_searches_are_untouched(local_client):
    home = body(local_client.get("/all/"))
    assert 'href="/pr/nightscout/Trio/9001/?project=trio"' in home
    assert '<option value="jwoglom/TandemKit"' in home  # the filter still sends the full name
    assert local_client.get("/all/?repo=jwoglom/TandemKit").status_code == 200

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
    assert 'placeholder="Search: owner/repo#PR or GitHub link"' in home


def test_the_confirm_form_posts_to_the_same_addresses(local_client):
    from tests.test_runs_flow import ask

    html = body(ask(local_client))
    assert 'action="/pr/jwoglom/TandemKit/9004/test/start/"' in html
    assert 'href="/pr/jwoglom/TandemKit/9004/testing/"' in html
