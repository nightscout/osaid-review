"""Each person's tabs over the pull request lists (hometabs): what they start with, how a saved
arrangement is read, every change the tab bar can make, and the pages that follow from them."""

import re

import pytest

from hometabs.layout import (
    ALL,
    MAX_GROUP_REPOS,
    MAX_GROUPS,
    MINE,
    Editor,
    TabChangeError,
    resolve,
)
from hometabs.models import TabSettings
from registry import get_registry
from tests.pulls_helpers import Spy, body, discover, gateway_from, post, shipped_data, switch

EVERY_PROJECT = ["trio", "loop", "nocturne", "rockit", "unifiedaid", "simulators"]


def ids(tabs):
    return [t.id for t in tabs]


def edited(layout, change):
    """The layout after one change, as the next page would read it."""
    registry = get_registry()
    editor = Editor(registry, layout)
    change(editor)
    return resolve(registry, editor.saved(), layout.involved)


# ---------------------------------------------------------------- what everyone starts with


def test_someone_who_never_changed_anything_sees_your_projects_then_their_own_projects():
    layout = resolve(get_registry(), None, {"nocturne", "trio"})
    assert ids(layout.shown) == [MINE, "trio", "nocturne"]  # in the config's order
    assert layout.default.id == MINE
    assert ids(layout.hidden) == [ALL, "loop", "rockit", "unifiedaid", "simulators"]
    assert not layout.saved


def test_the_tab_opened_first_links_to_the_home_page_and_the_others_to_their_own_address():
    layout = resolve(get_registry(), None, {"trio"})
    paths = {e["id"]: e["path"] for e in layout.shown_entries + layout.hidden_entries}
    assert paths == {
        MINE: "/",
        "trio": "/p/trio/",
        ALL: "/all/",
        **{key: f"/p/{key}/" for key in EVERY_PROJECT if key != "trio"},
    }


def test_when_what_they_are_part_of_cannot_be_known_every_project_is_shown():
    layout = resolve(get_registry(), None, None)
    assert ids(layout.shown) == [MINE, *EVERY_PROJECT]


def test_with_nobody_signed_in_every_tab_is_shown_as_the_bar_always_was():
    layout = resolve(get_registry(), nobody=True)
    assert ids(layout.shown) == [MINE, ALL, *EVERY_PROJECT]
    assert layout.hidden == ()


# ---------------------------------------------------------------- what was saved


@pytest.mark.parametrize(
    "junk",
    [
        "not a layout",
        [1, 2],
        {"shown": 5, "groups": "x", "default": 3},
        {"shown": [None, 7], "groups": [{"number": "1", "name": "x"}, {"number": 2}]},
    ],
)
def test_a_saved_arrangement_that_makes_no_sense_never_breaks_the_page(junk):
    layout = resolve(get_registry(), junk, {"trio"})
    assert layout.shown  # always at least one tab
    assert layout.default in layout.shown


def test_tabs_that_no_longer_exist_are_dropped_from_what_was_saved():
    saved = {
        "shown": ["gone", "loop", MINE, "g:9"],
        "known": EVERY_PROJECT,
        "involved": ["trio"],
        "default": "gone",
    }
    layout = resolve(get_registry(), saved, {"trio"})
    assert ids(layout.shown) == ["loop", MINE]  # trio was hidden by them while part of it
    assert layout.default.id == "loop"  # the first shown, when the one saved is gone


def test_a_project_added_to_the_config_later_is_shown_if_they_are_part_of_it():
    known = [k for k in EVERY_PROJECT if k not in ("rockit", "simulators")]
    saved = {"shown": [MINE], "known": known, "involved": []}
    layout = resolve(get_registry(), saved, {"rockit"})
    assert ids(layout.shown) == [MINE, "rockit"]
    assert "simulators" in ids(layout.hidden)  # new too, but they are not part of it


def test_a_project_they_become_part_of_later_is_shown_and_one_they_hid_stays_hidden():
    saved = {"shown": [MINE], "known": EVERY_PROJECT, "involved": ["trio"]}
    layout = resolve(get_registry(), saved, {"trio", "loop"})
    assert ids(layout.shown) == [MINE, "loop"]  # loop is new to them; trio they hid


def test_in_an_outage_nothing_is_taken_to_have_changed_since_they_saved():
    saved = {"shown": [MINE], "known": EVERY_PROJECT, "involved": ["trio"]}
    layout = resolve(get_registry(), saved, None)
    assert ids(layout.shown) == [MINE]


# ---------------------------------------------------------------- changing them


@pytest.fixture
def fresh():
    return resolve(get_registry(), None, {"trio", "loop"})


def test_a_new_order_keeps_the_tabs_named_and_hides_the_rest(fresh):
    layout = edited(fresh, lambda e: e.order(["loop", ALL, "nope", "loop", MINE]))
    assert ids(layout.shown) == ["loop", ALL, MINE]
    assert "trio" in ids(layout.hidden)
    assert layout.saved


def test_the_last_shown_tab_cannot_be_hidden(fresh):
    editor = Editor(get_registry(), fresh)
    with pytest.raises(TabChangeError):
        editor.order(["nope"])
    editor.hide("trio")
    editor.hide("loop")
    with pytest.raises(TabChangeError, match="at least one"):
        editor.hide(MINE)


def test_show_hide_and_move(fresh):
    layout = edited(fresh, lambda e: (e.show("rockit"), e.hide(MINE), e.move("rockit", -1)))
    assert ids(layout.shown) == ["trio", "rockit", "loop"]
    assert layout.default.id == "trio"  # the one opened first was hidden: the first shown


def test_an_unknown_tab_is_refused(fresh):
    with pytest.raises(TabChangeError):
        Editor(get_registry(), fresh).show("nothing")


def test_the_tab_opened_first_is_kept_and_is_always_shown(fresh):
    layout = edited(fresh, lambda e: e.make_default("simulators"))
    assert layout.default.id == "simulators"
    assert ids(layout.shown) == [MINE, "trio", "loop", "simulators"]
    paths = {e["id"]: e["path"] for e in layout.shown_entries}
    assert paths["simulators"] == "/" and paths[MINE] == "/mine/"


def test_a_group_is_added_at_the_end_and_numbered(fresh):
    registry = get_registry()
    editor = Editor(registry, fresh)
    first = editor.add_group("  Pump   work ", ["simulators", "trio", "nothing"])
    second = editor.add_group("Other", ["loop"])
    layout = resolve(registry, editor.saved(), {"trio", "loop"})
    assert (first, second) == (1, 2)
    assert ids(layout.shown)[-2:] == ["g:1", "g:2"]
    group = layout.group(1)
    assert group.name == "Pump work"
    assert group.projects == ("trio", "simulators")  # the config's order, unknown ones dropped
    assert layout.tab("g:1").own_path == "/g/1/"


def test_a_deleted_group_number_is_not_given_again(fresh):
    registry = get_registry()
    editor = Editor(registry, fresh)
    editor.add_group("One", ["loop"])
    editor.delete_group(1)
    layout = resolve(registry, editor.saved(), {"trio", "loop"})
    assert layout.groups == ()
    assert Editor(registry, layout).add_group("Two", ["loop"]) == 2


@pytest.mark.parametrize(
    ("name", "projects", "words"),
    [
        ("", ["trio"], "name"),
        ("x" * 41, ["trio"], "40 characters"),
        ("Fine", [], "at least one project or repository"),
        ("Fine", ["nothing"], "at least one project or repository"),
    ],
)
def test_a_group_needs_a_name_and_a_project(fresh, name, projects, words):
    with pytest.raises(TabChangeError, match=words):
        Editor(get_registry(), fresh).add_group(name, projects)


def test_a_group_can_be_renamed_and_given_other_projects(fresh):
    registry = get_registry()
    editor = Editor(registry, fresh)
    editor.add_group("One", ["loop"])
    editor.edit_group(1, "Renamed", ["nocturne", "rockit"])
    layout = resolve(registry, editor.saved(), {"trio", "loop"})
    assert layout.group(1).name == "Renamed"
    assert layout.group(1).projects == ("nocturne", "rockit")
    with pytest.raises(TabChangeError):
        Editor(registry, layout).edit_group(7, "x", ["loop"])


def test_there_is_a_limit_to_the_number_of_groups(fresh):
    editor = Editor(get_registry(), fresh)
    for n in range(MAX_GROUPS):
        editor.add_group(f"G{n}", ["loop"])
    with pytest.raises(TabChangeError, match="up to"):
        editor.add_group("One more", ["loop"])


def test_a_groups_project_removed_from_the_config_drops_out_of_it():
    saved = {
        "shown": [MINE, "g:1"],
        "known": EVERY_PROJECT,
        "groups": [{"number": 1, "name": "G", "projects": ["gone", "loop"]}],
        "next_group": 2,
    }
    layout = resolve(get_registry(), saved, set())
    assert layout.group(1).projects == ("loop",)


REPOS = ["nightscout/Trio", "LoopKit/Loop", "jwoglom/TandemKit", "nightscout/nocturne"]


def test_a_group_can_be_made_of_single_repositories_alone_or_with_projects(fresh):
    registry = get_registry()
    editor = Editor(registry, fresh, REPOS)
    only_repos = editor.add_group(
        "Two repos", [], ["loopkit/loop", "LoopKit/Loop", "jwoglom/TandemKit"]
    )
    both = editor.add_group("Both", ["nocturne"], ["nightscout/Trio"])
    layout = resolve(registry, editor.saved(), {"trio", "loop"})
    # by the name offered, each once whatever case it was typed in
    assert layout.group(only_repos).repos == ("LoopKit/Loop", "jwoglom/TandemKit")
    assert layout.group(only_repos).projects == ()
    assert layout.group(both).projects == ("nocturne",)
    assert layout.group(both).repos == ("nightscout/Trio",)


def test_a_repository_no_project_lists_is_refused(fresh):
    with pytest.raises(TabChangeError, match="someone/elsewhere is not a repository"):
        Editor(get_registry(), fresh, REPOS).add_group("G", ["loop"], ["someone/elsewhere"])


def test_a_groups_repository_no_project_lists_any_more_is_dropped_when_it_is_edited():
    saved = {
        "shown": [MINE, "g:1"],
        "known": EVERY_PROJECT,
        "groups": [
            {"number": 1, "name": "G", "projects": [], "repos": ["gone/away", "LoopKit/Loop"]}
        ],
        "next_group": 2,
    }
    registry = get_registry()
    layout = resolve(registry, saved, set())
    assert layout.group(1).repos == ("gone/away", "LoopKit/Loop")  # kept until they edit it
    editor = Editor(registry, layout, REPOS)
    editor.edit_group(1, "G", [], ["gone/away", "LoopKit/Loop", "nightscout/Trio"])
    assert resolve(registry, editor.saved(), set()).group(1).repos == (
        "LoopKit/Loop",
        "nightscout/Trio",
    )


def test_there_is_a_limit_to_the_repositories_of_a_group(fresh):
    many = [f"owner/repo{n}" for n in range(MAX_GROUP_REPOS + 1)]
    with pytest.raises(TabChangeError, match=f"up to {MAX_GROUP_REPOS} repositories"):
        Editor(get_registry(), fresh, many).add_group("Big", [], many)


def test_saved_repositories_that_make_no_sense_are_ignored():
    saved = {
        "shown": [MINE, "g:1"],
        "groups": [
            {
                "number": 1,
                "name": "G",
                "projects": ["loop"],
                "repos": [7, "no-slash", "a/b/c", "x y/z", "A/B", "a/b"],
            },
            {"number": 2, "name": "H", "projects": ["loop"], "repos": "LoopKit/Loop"},
        ],
    }
    layout = resolve(get_registry(), saved, set())
    assert layout.group(1).repos == ("A/B",)
    assert layout.group(2).repos == ()


# ---------------------------------------------------------------- the pages


@pytest.fixture
def spy(db, use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    spy.reset()
    return spy


def numbers(html):
    return [int(n) for n in re.findall(r'<span class="muted mono">#(\d+)</span>', html)]


def page(client, path="/"):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


def bar(html):
    """The labels of the shown tabs, in order."""
    nav = html.split('<nav class="pr-tabs tab-list"')[1].split("</nav>")[0]
    return re.findall(r'data-label="([^"]*)"', nav)


def hidden(html):
    zone = html.split('data-tab-zone="hidden"')[1].split("</ol>")[0]
    return re.findall(r'data-label="([^"]*)"', zone)


def change(client, **data):
    data.setdefault("next", "/")
    return post(client, "/tabs/", **data)


def test_the_bar_starts_with_your_projects_then_the_projects_you_are_part_of(local_client, spy):
    html = page(local_client)  # example-dev: in Trio's team, nothing else
    assert bar(html) == ["Your projects", "Trio"]
    assert hidden(html) == [
        "All projects",
        "Loop",
        "Nocturne",
        "Rockit",
        "UnifiedAID",
        "Simulators",
    ]
    first = 'data-tab="mine" data-label="Your projects" data-default title="Opens first" href="/"'
    assert first in html
    switch(local_client, "sample-contributor")  # Trio's team and write on Nocturne
    assert bar(page(local_client)) == ["Your projects", "Trio", "Nocturne"]


def test_a_hidden_tab_still_shows_while_you_are_on_its_page(local_client, spy):
    html = page(local_client, "/all/")
    assert bar(html) == ["Your projects", "Trio"]
    assert 'data-visiting title="A hidden tab' in html
    assert 'href="/all/" class="here" aria-current="page">All projects</a>' in html


def test_hiding_and_showing_tabs_is_kept_for_the_person(local_client, spy):
    response = change(local_client, op="show", tab="rockit", next="/p/trio/?q=x")
    assert response.status_code == 302 and response["Location"] == "/p/trio/?q=x"
    change(local_client, op="hide", tab="trio")
    change(local_client, op="up", tab="rockit")
    assert bar(page(local_client)) == ["Rockit", "Your projects"]
    switch(local_client, "sample-contributor")  # someone else's tabs are their own
    assert bar(page(local_client)) == ["Your projects", "Trio", "Nocturne"]
    assert TabSettings.objects.count() == 1


def test_a_drag_saves_the_new_order_and_gets_the_tab_bar_back(local_client, spy):
    local_client.get("/strategies/")
    response = local_client.post(
        "/tabs/",
        {
            "op": "order",
            "order": "trio,all,mine",
            "current": "trio",
            "next": "/p/trio/",
            "csrfmiddlewaretoken": local_client.cookies["csrftoken"].value,
        },
        HTTP_X_REQUESTED_WITH="fetch",
    )
    assert response.status_code == 200
    fragment = body(response)
    assert fragment.lstrip().startswith('<div class="tabbar" data-tabbar data-current="trio"')
    assert bar(fragment) == ["Trio", "All projects", "Your projects"]
    assert 'href="/p/trio/" class="here" aria-current="page">Trio</a>' in fragment
    assert bar(page(local_client)) == ["Trio", "All projects", "Your projects"]


def test_the_home_page_opens_on_the_tab_you_choose(local_client, spy):
    change(local_client, op="default", tab="loop")  # Loop was hidden: choosing it shows it
    home = page(local_client)
    assert bar(home) == ["Your projects", "Trio", "Loop"]
    loop = 'data-default title="Opens first" href="/" class="here" aria-current="page">Loop</a>'
    assert loop in home
    assert numbers(home) == numbers(page(local_client, "/p/loop/"))
    assert 'href="/mine/">Your projects</a>' in home
    assert numbers(page(local_client, "/mine/")) == numbers(page(local_client, "/p/trio/"))


def test_a_group_has_its_own_tab_and_page(local_client, spy):
    response = change(local_client, op="group_new", name="Kits", projects=["loop", "nocturne"])
    assert response.status_code == 302 and response["Location"] == "/g/1/"
    html = page(local_client, "/g/1/")
    assert bar(html) == ["Your projects", "Trio", "Kits"]
    assert 'href="/g/1/" class="here" aria-current="page">Kits</a>' in html
    assert set(numbers(page(local_client, "/p/loop/"))) <= set(numbers(html))
    change(local_client, op="default", tab="g:1")
    assert numbers(page(local_client)) == numbers(html)

    change(local_client, op="group_edit", group="1", name="Only Loop", projects=["loop"])
    assert numbers(page(local_client, "/g/1/")) == numbers(page(local_client, "/p/loop/"))
    switch(local_client, "sample-contributor")
    assert local_client.get("/g/1/").status_code == 404  # nobody else's group
    switch(local_client, "example-dev")
    change(local_client, op="group_delete", group="1")
    assert local_client.get("/g/1/").status_code == 404
    assert bar(page(local_client)) == ["Your projects", "Trio"]


def test_a_change_that_cannot_be_made_is_said_in_the_tab_menu_once(local_client, spy):
    response = change(local_client, op="group_new", name="Empty")
    assert response.status_code == 302 and response["Location"] == "/"
    html = page(local_client)
    assert 'role="alert">Pick at least one project or repository for the group.</p>' in html
    assert "Pick at least one project" not in page(local_client)
    assert not TabSettings.objects.exists()


def test_reset_goes_back_to_the_usual_tabs(local_client, spy):
    change(local_client, op="hide", tab="trio")
    html = page(local_client)
    assert bar(html) == ["Your projects"]
    assert "Reset to the usual tabs" in html
    change(local_client, op="reset")
    html = page(local_client)
    assert bar(html) == ["Your projects", "Trio"]
    assert "Reset to the usual tabs" not in html


@pytest.mark.parametrize("target", ["https://example.com/", "//example.com/x", "p/trio/"])
def test_a_change_only_ever_comes_back_to_this_site(local_client, spy, target):
    response = change(local_client, op="show", tab="loop", next=target)
    assert response["Location"] == "/"


def test_changes_need_the_pages_csrf_token(local_client, spy):
    assert local_client.post("/tabs/", {"op": "show", "tab": "loop"}).status_code == 403
    assert local_client.get("/tabs/").status_code == 405


def test_the_group_form_says_a_project_brings_in_all_its_repositories(local_client, spy):
    html = page(local_client)
    form = html.split('<input type="hidden" name="op" value="group_new">')[1].split("</form>")[0]
    assert (
        "A project brings in every one of its repositories, including any it gains later." in form
    )
    assert (
        '<span class="tab-check-name">Loop</span><span class="tab-repo-count">all 14 repos</span>'
        in form
    )
    assert (
        '<span class="tab-check-name">Nocturne</span><span class="tab-repo-count">all 1 repo</span>'
        in form
    )
    assert 'title="All 14 repositories of Loop"' in form
    # every repository of every project, once, to pick one by one
    assert '<select id="tab-repos-new" name="repos" multiple' in form
    assert form.count('<option value="jwoglom/TandemKit" data-projects="Trio, Loop">') == 1
    assert '<option value="nightscout/nocturne" data-projects="Nocturne">' in form


def test_a_group_of_single_repositories_lists_only_their_pull_requests(local_client, spy):
    response = change(local_client, op="group_new", name="Picked", repos=["LoopKit/Loop"])
    assert response.status_code == 302 and response["Location"] == "/g/1/"
    assert numbers(page(local_client, "/g/1/")) == [9010]

    # a repository of a project shows that repository alone, not the rest of its project
    change(local_client, op="group_edit", group="1", name="Picked", repos=["nightscout/Trio"])
    assert set(numbers(page(local_client, "/g/1/"))) == {9001, 9002, 9003}

    # with a whole project, both
    change(
        local_client,
        op="group_edit",
        group="1",
        name="Picked",
        projects=["nocturne"],
        repos=["jwoglom/TandemKit", "nightscout/Trio"],
    )
    html = page(local_client, "/g/1/")
    assert set(numbers(html)) == {9001, 9002, 9003, 9004, 9020}
    # the edit form shows what the group has
    edit = html.split('<input type="hidden" name="group" value="1">')[1].split("</form>")[0]
    assert '<option value="jwoglom/TandemKit" data-projects="Trio, Loop" selected>' in edit
    assert '<option value="LoopKit/Loop" data-projects="Loop">' in edit
    assert 'value="nocturne" checked>' in edit


def test_a_repository_typed_that_no_project_lists_is_said_in_the_tab_menu(local_client, spy):
    change(local_client, op="group_new", name="Odd", repos=["someone/elsewhere"])
    html = page(local_client)
    assert 'role="alert">someone/elsewhere is not a repository of any project here.</p>' in html
    assert not TabSettings.objects.exists()
