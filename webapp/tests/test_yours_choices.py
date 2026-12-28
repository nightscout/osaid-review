"""A person's own say on Your projects: any project can be added to it or left out of it, and
put back to automatic, wherever "your projects" is used; it never changes what they may do."""

import pytest

from hometabs.models import ProjectChoiceForYours
from tests.pulls_helpers import Spy, discover, gateway_from, post, shipped_data, switch
from tests.test_hometabs import bar
from tests.test_pulls_yours import numbers, page

LOOP_ONLY = 9010  # LoopKit/Loop
TRIO_ONLY = {9001, 9002, 9003}


@pytest.fixture
def spy(db, use_gateway):
    spy = use_gateway(Spy(gateway_from(shipped_data())))
    discover()
    spy.reset()
    return spy


def choose(client, next="/", **choices):
    data = {f"project:{key}": value for key, value in choices.items()}
    return post(client, "/tabs/yours/", op="save", next=next, **data)


def test_a_project_can_be_added_left_out_and_put_back(local_client, spy):
    html = page(local_client)  # example-dev: automatic is Trio
    assert "data-yours-menu" in html and "Automatic (included)" in html
    assert LOOP_ONLY not in numbers(html) and set(numbers(html)) >= TRIO_ONLY

    response = choose(local_client, next="/mine/?group=repo", loop="in", trio="out")
    assert response.status_code == 302 and response["Location"] == "/mine/?group=repo"
    html = page(local_client)
    assert LOOP_ONLY in numbers(html) and not TRIO_ONLY & set(numbers(html))
    assert numbers(page(local_client, "/mine/")) == numbers(html)
    assert bar(html) == ["Your projects", "Trio"]  # the tabs are arranged on their own

    choose(local_client, loop="auto", trio="auto")
    html = page(local_client)
    assert LOOP_ONLY not in numbers(html) and set(numbers(html)) >= TRIO_ONLY
    assert not ProjectChoiceForYours.objects.exists()


def test_the_choices_are_the_persons_own_and_reset_removes_them(local_client, spy):
    choose(local_client, loop="in")
    switch(local_client, "sample-contributor")
    assert LOOP_ONLY not in numbers(page(local_client))
    switch(local_client, "example-dev")
    assert LOOP_ONLY in numbers(page(local_client))
    post(local_client, "/tabs/", op="reset", next="/")  # the tabs' reset is not this one
    assert LOOP_ONLY in numbers(page(local_client))
    post(local_client, "/tabs/yours/", op="reset", next="/")
    assert LOOP_ONLY not in numbers(page(local_client))


def test_leaving_every_project_out_says_how_to_get_them_back(local_client, spy):
    choose(local_client, trio="out")
    html = page(local_client)
    assert not numbers(html) and "choose them in the menu beside the tab" in html


def test_unknown_projects_and_values_are_not_kept(local_client, spy):
    choose(local_client, nope="in", loop="maybe")
    assert not ProjectChoiceForYours.objects.exists()
    assert local_client.post("/tabs/yours/", {"project:loop": "in"}).status_code == 403
    assert local_client.get("/tabs/yours/").status_code == 405


def test_adding_a_project_gives_no_right_to_test_it(local_client, spy):
    before = local_client.get("/api/v1/me/").json()
    choose(local_client, loop="in")
    assert local_client.get("/api/v1/me/").json() == before
