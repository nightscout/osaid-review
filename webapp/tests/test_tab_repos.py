"""A person's own repositories for a project's or a group's tab: the usual ones but some, or
only the ones they choose; wherever that tab's set is used, and never what they may do."""

import pytest

from hometabs.layout import MAX_TAB_REPOS, RepoRule, TabChangeError, repo_rule
from hometabs.models import TabRepos
from tests.pulls_helpers import Spy, body, discover, gateway_from, post, shipped_data, switch
from tests.test_pulls_yours import numbers, page

TRIO = "nightscout/Trio"
TANDEMKIT = "jwoglom/TandemKit"
LOOP = "LoopKit/Loop"


@pytest.fixture
def spy(db, use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    spy.reset()
    return spy


def choose(client, tab, mode, repos=(), next="/"):
    field = "repos" if mode == "only" else "exclude"
    return post(client, "/tabs/repos/", tab=tab, mode=mode, next=next, **{field: list(repos)})


def repos_shown(html):
    """The repositories the list's Repository filter offers."""
    options = html.split('name="repo"')[1].split("</select>")[0]
    return {part.split('"')[0] for part in options.split('<option value="')[1:]} - {""}


def group(client, **fields):
    response = post(client, "/tabs/", op="group_new", **fields)
    return response["Location"]


# ---------------------------------------------------------------- the rule


def test_what_the_form_asks_for():
    offered = [TRIO, TANDEMKIT]
    assert repo_rule("default", [TRIO], offered) is None
    assert repo_rule("exclude", [], offered) is None
    assert repo_rule("exclude", [TRIO.upper()], offered) == RepoRule("exclude", (TRIO,))
    assert repo_rule("only", [TRIO, TRIO], offered) == RepoRule("only", (TRIO,))
    with pytest.raises(TabChangeError):
        repo_rule("only", [], offered)
    with pytest.raises(TabChangeError):
        repo_rule("only", ["someone/else"], offered)
    with pytest.raises(TabChangeError):
        repo_rule("bogus", [], offered)
    with pytest.raises(TabChangeError):
        many = [f"a/r{n}" for n in range(MAX_TAB_REPOS + 1)]
        repo_rule("only", many, many)
    # one no longer offered that was already chosen is dropped, not refused
    before = RepoRule("only", ("gone/repo", TRIO))
    assert repo_rule("only", ["gone/repo", TRIO], offered, before) == RepoRule("only", (TRIO,))


@pytest.mark.parametrize(
    "mode,repos",
    [("junk", [TRIO]), ("only", "x"), ("only", [7, "no-slash"]), ("exclude", []), (None, None)],
)
def test_a_saved_row_that_makes_no_sense_is_the_usual_repositories(mode, repos):
    assert RepoRule.read(mode, repos) is None


# ---------------------------------------------------------------- on the pages


def test_a_repository_left_out_of_a_project_tab_and_put_back(local_client, spy):
    html = page(local_client, "/p/trio/")
    assert "data-repos-menu" in html and {TRIO, TANDEMKIT} <= repos_shown(html)
    nav = html.split('data-tab-zone="shown"')[1].split("</nav>")[0]
    assert "data-repos-menu" in nav  # in the row of tabs, beside the selected one
    assert html.count("data-repos-menu") == 1
    assert "data-repos-menu" in page(local_client, "/p/loop/")  # a hidden tab, visited
    assert "data-repos-menu" not in page(local_client, "/all/")
    before = set(numbers(html))

    response = choose(local_client, "trio", "exclude", [TANDEMKIT], next="/p/trio/?group=repo")
    assert response.status_code == 302 and response["Location"] == "/p/trio/?group=repo"
    html = page(local_client, "/p/trio/")
    assert TANDEMKIT not in repos_shown(html) and TRIO in repos_shown(html)
    assert set(numbers(html)) < before
    assert f'value="{TANDEMKIT}" checked' in html and " of " in html.split("data-repos-menu")[1]
    assert numbers(page(local_client, f"/p/trio/?repo={TANDEMKIT}")) == []

    choose(local_client, "trio", "default")
    assert set(numbers(page(local_client, "/p/trio/"))) == before
    assert not TabRepos.objects.exists()


def test_only_the_chosen_repositories_from_any_project(local_client, spy):
    choose(local_client, "trio", "only", [LOOP])
    html = page(local_client, "/p/trio/")
    assert repos_shown(html) == {LOOP} and numbers(html) == [9010]
    assert "1 chosen" in html
    # the refresh button reads those alone
    spy.reset()
    post(local_client, "/p/trio/")
    assert {call[1] for call in spy.calls if call[0] == "list_open_pulls"} <= {LOOP}
    # nothing of it reaches All projects
    assert TRIO in repos_shown(page(local_client, "/all/"))


def test_your_projects_follows_each_projects_choice(local_client, spy):
    before = set(numbers(page(local_client, "/mine/")))
    choose(local_client, "trio", "exclude", [TANDEMKIT])
    html = page(local_client, "/mine/")
    assert TANDEMKIT not in repos_shown(html) and set(numbers(html)) < before
    choose(local_client, "trio", "only", [LOOP])
    assert numbers(page(local_client, "/mine/")) == [9010]
    assert "data-repos-menu" not in page(local_client, "/mine/")


def test_a_group_has_its_own_choice_and_a_projects_does_not_reach_it(local_client, spy):
    path = group(local_client, name="Mine", projects=["trio"])
    everything = set(numbers(page(local_client, path)))
    choose(local_client, "trio", "exclude", [TANDEMKIT])
    assert set(numbers(page(local_client, path))) == everything

    choose(local_client, "g:1", "exclude", [TANDEMKIT])
    assert TANDEMKIT not in repos_shown(page(local_client, path))
    choose(local_client, "g:1", "only", [LOOP])
    assert numbers(page(local_client, path)) == [9010]
    choose(local_client, "g:1", "default")
    assert set(numbers(page(local_client, path))) == everything


def test_a_groups_choice_goes_with_the_group(local_client, spy):
    group(local_client, name="One", projects=["trio"])
    choose(local_client, "g:1", "only", [LOOP])
    choose(local_client, "trio", "only", [LOOP])
    post(local_client, "/tabs/", op="group_delete", group="1")
    assert list(TabRepos.objects.values_list("tab", flat=True)) == ["trio"]
    group(local_client, name="Two", projects=["trio"])
    choose(local_client, "g:2", "only", [LOOP])
    post(local_client, "/tabs/", op="reset")
    assert list(TabRepos.objects.values_list("tab", flat=True)) == ["trio"]


def test_the_choice_is_the_persons_own(local_client, spy):
    choose(local_client, "trio", "only", [LOOP])
    switch(local_client, "sample-contributor")
    assert TRIO in repos_shown(page(local_client, "/p/trio/"))


def test_what_cannot_be_saved_is_said_on_that_tab_once(local_client, spy):
    choose(local_client, "trio", "only", [])
    assert "Pick at least one repository" in body(local_client.get("/p/trio/"))
    assert "Pick at least one repository" not in body(local_client.get("/p/trio/"))
    for tab in ("all", "mine", "nothing", "g:9"):
        choose(local_client, tab, "only", [LOOP])
    choose(local_client, "trio", "only", ["someone/else"])
    assert not TabRepos.objects.exists()


def test_stale_names_are_ignored(local_client, spy):
    choose(local_client, "trio", "only", [LOOP])
    TabRepos.objects.update(repos=["gone/repo", LOOP])
    assert numbers(page(local_client, "/p/trio/")) == [9010]
    TabRepos.objects.update(repos=["gone/repo"])
    assert "None of the repositories chosen" in page(local_client, "/p/trio/")


def test_saving_needs_a_csrf_token_and_a_post(local_client, spy):
    assert local_client.get("/tabs/repos/").status_code == 405
    assert local_client.post("/tabs/repos/", {"tab": "trio"}).status_code == 403


# ---------------------------------------------------------------- Your projects alone


def yours(client, key, mode, repos=(), **more):
    field = "repos" if mode == "only" else "exclude"
    data = {f"mode:{key}": mode, f"{field}:{key}": list(repos), **more}
    return post(client, "/tabs/yours/", op="save", next="/mine/", **data)


def test_your_projects_has_its_own_choice_that_leaves_the_tab_alone(local_client, spy):
    mine = set(numbers(page(local_client, "/mine/")))
    tab = set(numbers(page(local_client, "/p/trio/")))
    html = page(local_client, "/mine/")
    assert 'name="mode:trio" value="tab" checked' in html

    yours(local_client, "trio", "exclude", [TANDEMKIT])
    html = page(local_client, "/mine/")
    assert TANDEMKIT not in repos_shown(html) and set(numbers(html)) < mine
    assert "the usual ones, 1 left out" in html
    assert numbers(page(local_client)) == numbers(html)  # the home page
    assert set(numbers(page(local_client, "/p/trio/"))) == tab
    spy.reset()
    post(local_client, "/mine/")
    assert TANDEMKIT not in {c[1] for c in spy.calls if c[0] == "list_open_pulls"}

    yours(local_client, "trio", "only", [LOOP])
    assert numbers(page(local_client, "/mine/")) == [9010]
    assert set(numbers(page(local_client, "/p/trio/"))) == tab

    yours(local_client, "trio", "tab")
    assert set(numbers(page(local_client, "/mine/"))) == mine
    assert not TabRepos.objects.exists()


def test_your_projects_can_differ_from_a_narrowed_tab(local_client, spy):
    mine = set(numbers(page(local_client, "/mine/")))
    choose(local_client, "trio", "only", [LOOP])
    yours(local_client, "trio", "default")
    assert set(numbers(page(local_client, "/mine/"))) == mine
    assert numbers(page(local_client, "/p/trio/")) == [9010]
    # "except some" with nothing ticked is the usual ones too, not the tab's
    yours(local_client, "trio", "exclude")
    assert set(numbers(page(local_client, "/mine/"))) == mine

    post(local_client, "/tabs/yours/", op="reset", next="/")  # which projects, not which repos
    assert TabRepos.objects.filter(tab="yours:trio").exists()
    post(local_client, "/tabs/yours/", op="reset_repos", next="/")
    assert numbers(page(local_client, "/mine/")) == [9010]
    assert list(TabRepos.objects.values_list("tab", flat=True)) == ["trio"]


def test_your_projects_choice_works_with_which_projects_are_in(local_client, spy):
    yours(local_client, "loop", "only", [LOOP], **{"project:loop": "in", "project:trio": "out"})
    assert numbers(page(local_client, "/mine/")) == [9010]


def test_one_project_that_cannot_be_saved_is_said_and_the_rest_saved(local_client, spy):
    yours(local_client, "trio", "only", [], **{"mode:loop": "only", "repos:loop": [LOOP]})
    assert "Trio: Pick at least one repository" in body(local_client.get("/mine/"))
    assert list(TabRepos.objects.values_list("tab", flat=True)) == ["yours:loop"]


# ---------------------------------------------------------------- leaving out in the group form


def test_a_new_group_can_leave_repositories_out_of_its_projects(local_client, spy):
    html = page(local_client)
    assert f'name="exclude:trio" value="{TANDEMKIT}"' in html
    path = group(
        local_client,
        name="Mine",
        projects=["trio"],
        exclusions="1",
        **{"exclude:trio": [TANDEMKIT], "exclude:loop": [LOOP]},  # Loop is not ticked
    )
    rule = TabRepos.objects.get()
    assert (rule.tab, rule.mode, rule.repos) == ("g:1", "exclude", [TANDEMKIT])
    html = page(local_client, path)
    assert TANDEMKIT not in repos_shown(html)
    assert f'name="exclude" value="{TANDEMKIT}" checked' in html  # the tab's own menu
    assert f'name="exclude:trio" value="{TANDEMKIT}" checked' in html  # the group's form

    edit = {"op": "group_edit", "group": "1", "name": "Mine", "projects": ["trio"]}
    post(local_client, "/tabs/", exclusions="1", **edit)
    assert not TabRepos.objects.exists()


def test_editing_a_group_keeps_what_its_form_cannot_show(local_client, spy):
    group(local_client, name="Mine", projects=["trio"], repos=[LOOP])
    choose(local_client, "g:1", "exclude", [LOOP, TANDEMKIT])
    edit = {"op": "group_edit", "group": "1", "name": "Mine", "projects": ["trio"]}
    post(local_client, "/tabs/", exclusions="1", repos=[LOOP], **edit, **{"exclude:trio": []})
    assert TabRepos.objects.get().repos == [LOOP]
    choose(local_client, "g:1", "only", [LOOP])
    post(local_client, "/tabs/", exclusions="1", **edit, **{"exclude:trio": [TANDEMKIT]})
    assert TabRepos.objects.get().mode == "only"
    assert "changes here do not alter what it lists" in page(local_client, "/g/1/")


def test_a_repository_the_group_does_not_have_cannot_be_left_out(local_client, spy):
    change = {"name": "Mine", "projects": ["trio"], "exclusions": "1"}
    post(local_client, "/tabs/", op="group_new", **change, **{"exclude:trio": ["someone/else"]})
    assert not TabRepos.objects.exists()
    assert "is not a repository this tab can list" in body(local_client.get("/"))
