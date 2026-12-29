"""Who a pull request is assigned to: on the lists and its page, and changing it on GitHub
(pulls/assign.py, github/assigner.py)."""

import re
from dataclasses import replace

import pytest

from github import GitHubUnavailable, assigner, commenter
from github.fixtures import Identity
from github.gateway import Participant, PullInfo, RowFacts
from pulls import events, sync
from pulls.models import PullRequest, Repository
from runs.models import AuditEvent
from tests.conftest import make_gateway
from tests.pulls_helpers import (
    Spy,
    body,
    discover,
    gateway_from,
    post,
    shipped_data,
    switch,
)

TRIO = "nightscout/Trio"
NOCTURNE = "nightscout/nocturne"
PAGE = f"/pr/{NOCTURNE}/9020/"
FORM = f"{PAGE}assignees/"
ASSIGNED = {
    9001: ["another-example"],
    9002: ["example-dev", "sample-contributor"],
    9020: ["sample-contributor"],
}


@pytest.fixture
def spy(db, use_gateway):
    data = shipped_data()
    for pull in data["pulls"]:
        pull["assignees"] = ASSIGNED.get(pull["number"], [])
    spy = use_gateway(Spy(gateway_from(data)))
    discover()
    spy.calls.clear()
    return spy


def page(client, path, status=200):
    response = client.get(path)
    assert response.status_code == status, path
    html = body(response)
    assert "{#" not in html and "#}" not in html, path
    return html


def numbers(html):
    return [int(n) for n in re.findall(r'<span class="muted mono">#(\d+)</span>', html)]


def headings(html):
    return re.findall(
        r'<h2 class="prgroup-name">([^<]+) <span class="prgroup-count">(\d+)</span>', html
    )


def card(html):
    return html.split("data-assignees>")[1].split("</section>")[0]


def saved(number=9020) -> list[str]:
    return PullRequest.objects.get(number=number).assignees


def github_assigns(spy, number, *logins):
    """Someone changes the assignees on GitHub itself."""
    spy.inner.pulls = [
        replace(p, assignees=logins) if p.number == number else p for p in spy.inner.pulls
    ]


def writes(spy) -> list[tuple]:
    return [call for call in spy.calls if call[0] == "assign"]


# ---------------------------------------------------------------- the lists


def facts(spy, number, review="", repo=TRIO, people=()):
    """Say what GitHub reports of one pull request's reviews."""
    head = spy.inner.get_pull(repo, number).head_sha
    spy.inner.facts[(repo, number)] = RowFacts(
        number, head, "success", 0, 0, 1, review, 0, 1, 1, people=people
    )


def row(html, number):
    """The markup of one pull request's (first) row."""
    start = html.index(f'<span class="muted mono">#{number}</span>')
    ends = [html.find(m, start) for m in ('<div class="prrow">', "<details", "</main>")]
    return html[html.rindex('<div class="prrow">', 0, start) : min(e for e in ends if e != -1)]


def cell(html, number):
    """A row's Reviews cell."""
    found = row(html, number).split('class="prrow-reviews">')[1].split('class="prrow-checks">')[0]
    return lines(found)


NOBODY = '<span class="prrow-assignee prrow-assignee-none">No assignee</span>'
MARK = '<span class="prrow-assignee-mark" aria-hidden="true">\U0001f4cb</span>'


def named(*logins, hidden=()):
    """The assignee block of a Reviews cell, as `lines` gives a cell's."""
    more = len(hidden)
    heading = "Assignees:" if len(logins) + more > 1 else "Assignee:"
    items = [f'<li title="{login}">{login}</li>' for login in logins]
    if more:
        title = ", ".join(hidden)
        items.append(f'<li class="prrow-assignees-more" title="{title}">+{more} more</li>')
    return (
        f'<div class="prrow-assignee"><span class="prrow-assignee-head">{MARK}{heading}</span>'
        f'<ul class="prrow-assignees">{"".join(items)}</ul></div>'
    )


def lines(found):
    """Markup without the space between its tags."""
    return re.sub(r">\s+<", "><", found)


@pytest.mark.parametrize("review", ["", "review_required", "changes_requested"])
def test_the_reviews_cell_starts_with_the_assignee_until_approved(local_client, spy, review):
    for number in (9001, 9002, 9003):
        facts(spy, number, review)
    html = page(local_client, "/all/")
    one, several, nobody = (cell(html, n) for n in (9001, 9002, 9003))  # 9003 is a draft
    assert named("another-example") in one
    assert named("example-dev", "sample-contributor") in several
    assert NOBODY in nobody
    for found, words in ((one, "another-example</li>"), (nobody, "No assignee")):
        assert found.index(words) < found.index('class="rv ')  # above the review decision
    # said once in the row, not again beside the author
    assert "assigned to" not in row(html, 9001) + row(html, 9002)


@pytest.mark.parametrize("number", [9001, 9003])  # assigned to someone, and to nobody
def test_an_approved_pull_request_has_no_assignee_line(local_client, spy, number):
    facts(spy, number, "approved")
    html = page(local_client, "/all/")
    assert "prrow-assignee" not in cell(html, number)
    assert ">Approved</span>" in cell(html, number)
    # who it is assigned to is still said quietly, beside the author
    assert ("assigned to another-example</span>" in row(html, number)) == (number == 9001)


def test_an_approval_of_an_older_head_commit_does_not_hide_the_line(local_client, spy):
    facts(spy, 9001, "approved")
    page(local_client, "/all/")
    PullRequest.objects.filter(number=9001).update(head_sha="b" * 40)
    html = page(local_client, "/all/")
    assert named("another-example") in cell(html, 9001)
    assert 'class="rv ' not in cell(html, 9001)


def test_the_line_needs_no_review_facts(local_client, spy):
    spy.inner.facts_down = True
    html = page(local_client, "/all/")
    assert named("another-example") in cell(html, 9001)
    assert NOBODY in cell(html, 9003)


def test_an_assignee_who_also_reviewed_keeps_both(local_client, spy):
    facts(
        spy,
        9001,
        "changes_requested",
        people=(Participant("another-example", "changes_requested"),),
    )
    found = cell(page(local_client, "/all/"), 9001)
    assert named("another-example") in found
    assert "asked for changes: </span>another-example</li>" in found


def test_the_viewer_comes_first_and_the_author_and_bots_are_named_like_anyone(local_client, spy):
    github_assigns(spy, 9002, "dependabot[bot]", "sample-contributor", "Example-Dev")
    github_assigns(spy, 9001, "example-dev")  # its author
    facts(spy, 9001)
    facts(spy, 9002)
    html = page(local_client, "/all/")
    words = ("Example-Dev", "dependabot[bot]", "sample-contributor")
    assert named(*words) in cell(html, 9002)
    assert named("example-dev") in cell(html, 9001)


def test_many_assignees_are_counted_and_the_viewer_is_never_one_of_those(local_client, spy):
    github_assigns(spy, 9001, *(f"person-{n}" for n in range(8)), "example-dev")
    facts(spy, 9001)
    found = cell(page(local_client, "/all/"), 9001)
    hidden = [f"person-{n}" for n in range(2, 8)]
    assert named("example-dev", "person-0", "person-1", hidden=hidden) in found


def test_the_quiet_line_beside_the_author_is_capped_too(local_client, spy):
    github_assigns(spy, 9001, *(f"person-{n}" for n in range(4)), "example-dev")
    facts(spy, 9001, "approved")
    found = row(page(local_client, "/all/"), 9001)
    assert (
        "assigned to example-dev, person-0, person-1 "
        '<span title="person-2, person-3">+2 more</span></span>'
    ) in found


def test_an_empty_list_that_may_only_be_unread_is_not_called_nobody(local_client, spy):
    """A repository saved before assignees were kept has no ETag until it is read whole again."""
    facts(spy, 9001)
    facts(spy, 9003)
    page(local_client, "/all/")
    Repository.objects.update(etag="")
    html = page(local_client, "/all/")
    assert "prrow-assignee" not in cell(html, 9003)
    assert named("another-example") in cell(html, 9001)


def test_grouped_and_narrowed_lists_and_search_say_the_same(local_client, spy):
    facts(spy, 9001)
    facts(spy, 9003)
    for path in (
        "/all/?group=assignee",
        "/all/?group=project",
        "/all/?assignee=another-example",
        "/p/trio/",
        "/search/?q=Live+Activity",
    ):
        assert named("another-example") in cell(page(local_client, path), 9001), path
    assert NOBODY in cell(page(local_client, "/all/?assignee=@none"), 9003)


def test_a_closed_pull_request_has_no_assignee_line(local_client, spy):
    facts(spy, 9001)
    facts(spy, 9003)
    assert NOBODY in cell(page(local_client, "/all/"), 9003)
    PullRequest.objects.filter(number__in=(9001, 9003)).update(state="closed")
    html = page(local_client, "/search/?q=e")
    assert "prrow-assignee" not in cell(html, 9001) + cell(html, 9003)
    assert "assigned to another-example</span>" in row(html, 9001)


@pytest.mark.parametrize(
    ("asked", "found"),
    [
        ("example-dev", {9002}),
        ("Sample-Contributor", {9002, 9020}),  # without regard to case
        ("@me", {9002}),  # signed in as example-dev
        ("someone-else", set()),
    ],
)
def test_the_list_narrows_to_one_persons(local_client, spy, asked, found):
    assert set(numbers(page(local_client, f"/all/?assignee={asked}"))) == found


def test_the_list_narrows_to_those_assigned_to_nobody(local_client, spy):
    everything = set(numbers(page(local_client, "/all/")))
    assert set(numbers(page(local_client, "/all/?assignee=@none"))) == everything - set(ASSIGNED)


def test_the_assignee_menu_offers_the_people_assigned(local_client, spy):
    def options(path):
        menu = page(local_client, path).split('name="assignee"')[1].split("</select>")[0]
        return re.findall(r'value="([^"]*)"( selected)?>', menu)

    assert [value for value, _ in options("/all/")] == [
        "",
        "@me",
        "@none",
        "another-example",
        "example-dev",
        "sample-contributor",
    ]
    chosen = options("/all/?assignee=nobody-here")
    assert ("nobody-here", " selected") in chosen
    assert ("@none", " selected") in options("/all/?assignee=@none")


def test_the_assignee_is_kept_when_the_order_is_turned(local_client, spy):
    html = page(local_client, "/all/?assignee=@me&group=author")
    assert 'href="/all/?assignee=%40me&amp;group=author&amp;dir=asc"' in html


def test_grouped_by_assignee_a_pull_request_is_under_each_and_nobodys_come_last(local_client, spy):
    everything = numbers(page(local_client, "/all/"))
    html = page(local_client, "/all/?group=assignee")
    found = headings(html)
    assert [name for name, _ in found][:2] == ["another-example", "example-dev"]
    assert found[-1] == ("Not assigned", str(len(everything) - len(ASSIGNED)))
    assert numbers(html).count(9002) == 2


def test_grouped_by_author_the_headings_are_the_authors_by_name(local_client, spy):
    html = page(local_client, "/all/?group=author")
    names = [name for name, _ in headings(html)]
    assert len(names) > 1 and names == sorted(names, key=str.lower)
    assert sorted(numbers(html)) == sorted(numbers(page(local_client, "/all/")))


# ---------------------------------------------------------------- keeping up with GitHub


def test_a_change_on_github_reaches_the_saved_copy(local_client, spy):
    sync.refresh([NOCTURNE])
    assert saved() == ["sample-contributor"]
    github_assigns(spy, 9020, "example-dev")
    sync.refresh_changed([Repository.objects.get(full_name=NOCTURNE)], set())
    assert saved() == ["example-dev"]


def test_the_page_brings_the_saved_copy_up_to_date(local_client, spy, clock):
    page(local_client, PAGE)
    github_assigns(spy, 9020)
    clock.advance(3600)
    assert "Not assigned." in card(page(local_client, PAGE))
    assert saved() == []


def test_githubs_assigned_events_are_read():
    assert events.WANTED["pull_request"] is None  # every action, `assigned` among them


def test_a_pull_request_saved_before_assignees_were_read_has_none():
    assert PullInfo.assignees == ()


# ---------------------------------------------------------------- the card and its form


def test_the_card_names_them_and_opens_the_form(local_client, spy):
    found = card(page(local_client, PAGE))
    assert "<li>sample-contributor</li>" in found
    assert f'href="{FORM}?tab=overview"' in found
    assert f'data-assignees-edit="{FORM}?tab=overview&amp;part=1"' in found
    for tab in ("review", "testing"):
        assert f"{FORM}?tab={tab}" in card(page(local_client, f"{PAGE}{tab}/"))
    assert writes(spy) == []


def offered(html):
    return re.findall(
        r'<option value="([^"]+)"( selected)?>',
        html.split("assign-people")[2].split("</select>")[0],
    )


def test_the_form_offers_the_repositorys_people(local_client, spy):
    switch(local_client, "sample-contributor")
    for path in (FORM, f"{FORM}?part=1"):
        html = page(local_client, path)
        assert offered(html) == [("sample-contributor", " selected")], path
        assert "Assign to me" not in html  # they are already
        assert ("<html" in html) == (path == FORM)


def test_someone_who_could_not_assign_on_github_cannot_here(local_client, spy):
    html = page(local_client, f"{FORM}?part=1")  # example-dev may only read it
    assert "needs triage or write access to nightscout/nocturne" in html
    assert "<form" not in html
    response = post(local_client, FORM, assignees=["example-dev"])
    assert response.status_code == 403
    assert "needs triage or write access" in body(response)
    assert writes(spy) == []
    event = AuditEvent.objects.get(action=AuditEvent.ASSIGN_REFUSED)
    assert (event.login, event.repo, event.number) == ("example-dev", NOCTURNE, 9020)


def test_starting_a_projects_tests_is_not_enough(local_client, spy):
    # example-dev may start this project's tests, through its team
    response = post(local_client, f"/pr/{TRIO}/9001/assignees/", me="1")
    assert response.status_code == 403 and writes(spy) == []


@pytest.fixture
def two(spy, local_client):
    """A repository with two people who can be assigned, and the first of them signed in."""
    spy.inner.identities["another-example"].permissions[NOCTURNE.lower()] = "triage"
    switch(local_client, "sample-contributor")
    page(local_client, PAGE)
    return local_client


def test_the_assignee_is_changed_on_github_and_here(two, spy):
    assert offered(page(two, FORM)) == [
        ("another-example", ""),
        ("sample-contributor", " selected"),
    ]
    sent = {"was": ["sample-contributor"], "assignees": ["another-example"]}
    response = post(two, f"{FORM}?tab=review&project=nocturne", **sent)
    assert response.status_code == 302
    assert response["Location"] == f"{PAGE}review/?project=nocturne"
    assert writes(spy) == [("assign", NOCTURNE, 9020, ["another-example"], ["sample-contributor"])]
    assert saved() == ["another-example"]
    assert "<li>another-example</li>" in card(page(two, PAGE))
    event = AuditEvent.objects.get(action=AuditEvent.ASSIGN)
    assert event.login == "sample-contributor"
    assert event.detail == "add another-example; remove sample-contributor"


def test_someone_assigned_since_the_form_was_drawn_stays(two, spy):
    github_assigns(spy, 9020, "sample-contributor", "another-example")
    sent = {"was": ["sample-contributor"], "assignees": ["sample-contributor"]}
    assert post(two, FORM, **sent).status_code == 302
    assert writes(spy) == []
    assert saved() == ["sample-contributor", "another-example"]


def test_someone_taken_off_since_the_form_was_drawn_is_not_put_back(two, spy):
    github_assigns(spy, 9020)
    sent = {"was": ["sample-contributor"], "assignees": ["sample-contributor"]}
    assert post(two, FORM, **sent).status_code == 302
    assert writes(spy) == []


def test_assign_to_me_adds_the_person(two, spy):
    post(two, FORM, was=["sample-contributor"])  # nobody left
    assert saved() == []
    assert "Assign to me" in page(two, FORM)
    assert post(two, FORM, me="1").status_code == 302
    assert saved() == ["sample-contributor"]


def test_what_is_no_login_is_never_sent(two, spy):
    sent = {"was": ["sample-contributor"], "assignees": ["sample-contributor", "../x", "a b", ""]}
    assert post(two, FORM, **sent).status_code == 302
    assert writes(spy) == []


def test_more_than_github_takes_is_refused_before_it_is_asked(two, spy):
    response = post(two, FORM, assignees=[f"person-{n}" for n in range(10)])
    assert response.status_code == 400
    assert "at most 10 assignees" in body(response)
    assert writes(spy) == []


def test_someone_github_leaves_out_is_named(two, spy):
    response = post(two, FORM, was=["sample-contributor"], assignees=["no-access-example"])
    assert response.status_code == 502
    assert "GitHub did not assign no-access-example." in body(response)
    assert saved() == []  # the rest of the change was made


def test_when_access_cannot_be_checked_nothing_changes(two, spy, monkeypatch):
    def down(*args):
        raise GitHubUnavailable("down")

    monkeypatch.setattr(spy.inner, "repo_permission", down)
    response = post(two, FORM, was=["sample-contributor"])
    assert response.status_code == 503
    assert "could not be reached to check your access" in body(response)
    assert writes(spy) == [] and saved() == ["sample-contributor"]


# ---------------------------------------------------------------- the bot


class FakeApp:
    """Stands in for the bot App: answers each call from `answers`, (status, logins) in turn."""

    def __init__(self, *answers, issued="ghs_installation"):
        self.answers, self.token, self.sent = list(answers), issued, []

    def token_for_repo(self, repo):
        return self.token

    def installation_for_repo(self, repo):
        return 1 if self.token else None

    def _send(self, method, path, token, *, json=None, raise_on_trouble=True):
        self.sent.append((method, path, token, json))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, people = answer

        class Response:
            status_code = status

            @staticmethod
            def json():
                return {"assignees": [{"login": login} for login in people]}

        return Response()


@pytest.fixture
def bot(monkeypatch, settings):
    settings.LOCAL_MODE = None

    def use(app):
        monkeypatch.setattr(commenter, "bot_app", lambda: app)
        return app

    return use


def test_the_bot_adds_then_removes(bot):
    app = bot(FakeApp((201, ["a", "b"]), (200, ["b"])))
    assert assigner.change(TRIO, 7, add=["b"], remove=["a"]) == assigner.Changed(("b",))
    path = "/repos/nightscout/Trio/issues/7/assignees"
    assert app.sent == [
        ("POST", path, "ghs_installation", {"assignees": ["b"]}),
        ("DELETE", path, "ghs_installation", {"assignees": ["a"]}),
    ]


def test_someone_who_cannot_be_added_is_said_and_the_rest_stands(bot):
    bot(FakeApp((201, ["a"])))
    done = assigner.change(TRIO, 7, add=["a", "stranger"])
    assert done.assignees == ("a",)
    assert done.error.startswith("GitHub did not assign stranger.")


@pytest.mark.parametrize(
    ("app", "changed"),
    [
        (None, assigner.Changed(error=assigner.NO_BOT)),
        (FakeApp(issued=None), assigner.Changed(error=assigner.NOT_INSTALLED)),
        (FakeApp((403, [])), assigner.Changed(error=assigner.REFUSED)),
        (FakeApp((404, [])), assigner.Changed(error=assigner.REFUSED)),
        (FakeApp((422, [])), assigner.Changed(error="GitHub answered 422 to the change.")),
        (FakeApp(GitHubUnavailable("x")), assigner.Changed(error=assigner.UNREACHABLE)),
        (FakeApp(ValueError("x")), assigner.Changed(error=assigner.FAILED)),
        # added, then the removal failed: who is assigned now is still known
        (FakeApp((201, ["a", "b"]), (403, [])), assigner.Changed(("a", "b"), assigner.REFUSED)),
    ],
)
def test_a_refusal_is_said(bot, app, changed):
    bot(app)
    assert assigner.change(TRIO, 7, add=["b"], remove=["a"]) == changed


def test_a_server_reading_as_the_developer_changes_nothing(bot, settings):
    app = bot(FakeApp())
    settings.LOCAL_MODE = "live-read"
    assert assigner.change(TRIO, 7, add=["a"]).error == assigner.NOT_HERE
    assert not assigner.available(TRIO) and app.sent == []


def test_it_is_available_only_where_the_bot_is_installed(bot):
    bot(None)
    assert not assigner.available(TRIO)
    bot(FakeApp(issued=None))
    assert not assigner.available(TRIO)
    bot(FakeApp())
    assert assigner.available(TRIO)


@pytest.fixture
def member(client, use_gateway, django_user_model):
    """A deployed server's page, signed in as someone who may write to the repository."""
    identity = Identity(teams={"nightscout/trio-codeowners"}, permissions={TRIO: "write"})
    use_gateway(make_gateway(someone=identity))
    client.force_login(django_user_model.objects.create(username="someone"))
    return client


def test_deployed_the_change_is_the_bots(member, bot):
    app = bot(FakeApp((201, ["someone"])))
    path = f"/pr/{TRIO}/9001/"
    assert f'href="{path}assignees/?tab=overview"' in card(page(member, path))
    response = member.post(f"{path}assignees/?tab=overview", {"me": "1"})
    assert (response.status_code, response["Location"]) == (302, path)
    assert [(method, sent) for method, _, _, sent in app.sent] == [
        ("POST", {"assignees": ["someone"]})
    ]
    assert saved(9001) == ["someone"]


def test_where_the_bot_is_not_installed_the_card_links_to_github(member, bot):
    app = bot(FakeApp(issued=None))
    path = f"/pr/{TRIO}/9001/"
    found = card(page(member, path))
    assert "Change on GitHub" in found and "assignees/" not in found
    assert "not installed on it" in page(member, f"{path}assignees/")
    assert member.post(f"{path}assignees/", {"me": "1"}).status_code == 409
    assert app.sent == []


def test_the_persons_own_token_answers_where_only_it_can(member, bot, monkeypatch):
    from github import get_gateway

    bot(FakeApp())
    asked = []
    monkeypatch.setattr("pulls.assign.user_token", lambda request, renew: "their-token")
    monkeypatch.setattr(get_gateway(), "answers_permission", lambda repo: False)
    monkeypatch.setattr(
        get_gateway(),
        "repo_permission",
        lambda repo, login, token: asked.append((repo, login, token)) or "read",
    )
    assert member.post(f"/pr/{TRIO}/9001/assignees/", {"me": "1"}).status_code == 403
    assert asked[-1] == (TRIO, "someone", "their-token")


def test_a_sign_in_github_no_longer_takes_is_asked_for_again(member, bot, monkeypatch):
    from github import get_gateway

    app = bot(FakeApp())
    gateway = get_gateway()
    monkeypatch.setattr(gateway, "answers_permission", lambda repo: False)
    monkeypatch.setattr(gateway, "repo_permission", lambda repo, login, token: "none")
    path = f"/pr/{TRIO}/9001/assignees/"
    response = member.post(path, {"me": "1"})
    assert response.status_code == 403
    assert "Sign in with GitHub again to change assignees" in body(response)
    assert app.sent == []


def test_when_the_pull_request_cannot_be_read_nothing_changes(two, spy, monkeypatch):
    def down(*args):
        raise GitHubUnavailable("down")

    monkeypatch.setattr(spy.inner, "get_pull", down)
    response = post(two, FORM, was=["sample-contributor"])
    assert response.status_code == 503
    assert writes(spy) == [] and saved() == ["sample-contributor"]
