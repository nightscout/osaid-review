"""Who a pull request is assigned to, through the API and the MCP server: read, asked for, and
changed by the same code as the page's form (tests/test_assignees.py). The bot is a stand-in."""

import pytest

from runs.models import AuditEvent
from tests.pulls_helpers import switch
from tests.test_api_writes import Api, ok, refused
from tests.test_assignees import (  # noqa: F401  (fixtures)
    ASSIGNED,
    NOCTURNE,
    FakeApp,
    bot,
    github_assigns,
    page,
    saved,
    spy,
    two,
    writes,
)
from tests.test_mcp import Mcp, browser, connected, data  # noqa: F401  (fixtures)
from tests.test_tokens import call, gw, made, script  # noqa: F401  (fixtures)
from tokens.models import MCP_ACCESS, READ

TANDEM = "jwoglom/TandemKit"


def pk(number=9020) -> int:
    from pulls.models import PullRequest

    return PullRequest.objects.get(number=number).pk


# ---------------------------------------------------------------- reading


@pytest.fixture
def api(local_client, spy):  # noqa: F811
    """Signed in as example-dev, the lists read from the invented GitHub."""
    page(local_client, "/all/")
    return Api(local_client)


def test_a_pull_request_says_who_it_is_assigned_to(api):
    rows = {row["number"]: row for row in ok(api.get("pulls/?page_size=200"))["results"]}
    assert rows[9002]["assignees"] == ["example-dev", "sample-contributor"]
    assert all(row["assignees"] == ASSIGNED.get(n, []) for n, row in rows.items())
    assert ok(api.get(f"pulls/{pk()}/"))["assignees"] == ["sample-contributor"]


def test_the_filter_is_the_sites(api):
    def found(**asked):
        query = "&".join(f"{key}={value}" for key, value in asked.items())
        return {row["number"] for row in ok(api.get(f"pulls/?page_size=200&{query}"))["results"]}

    assert found(assignee="Sample-Contributor") == {9002, 9020}
    assert found(assignee="Sample-Contributor", project="nocturne") == {9020}
    assert found(assignee="@me") == {9002}  # signed in as example-dev
    assert found(assignee="someone-else") == set()
    assert found(assignee="@none") == found() - set(ASSIGNED)


# ---------------------------------------------------------------- changing, as a session


def test_people_are_added_and_taken_off(two, spy):  # noqa: F811
    api, path = Api(two), f"pulls/{pk()}/assignees/"
    answer = ok(api.post(path, {"add": ["Another-Example"], "remove": ["SAMPLE-contributor"]}))
    assert [name.lower() for name in answer["assignees"]] == ["another-example"]
    assert answer["id"] == pk() and saved() == answer["assignees"]
    assert writes(spy) == [("assign", NOCTURNE, 9020, ["Another-Example"], ["sample-contributor"])]
    event = AuditEvent.objects.get(action=AuditEvent.ASSIGN)
    assert (event.login, event.via_token) == ("sample-contributor", None)


def test_me_is_the_person(two, spy):  # noqa: F811
    api, path = Api(two), f"pulls/{pk()}/assignees/"
    assert ok(api.post(path, {"remove": ["@me"]}))["assignees"] == []
    assert ok(api.post(path, {"add": ["@me"]}))["assignees"] == ["sample-contributor"]


def test_only_a_difference_from_github_is_sent(two, spy):  # noqa: F811
    github_assigns(spy, 9020, "another-example")  # the saved copy does not know yet
    path = f"pulls/{pk()}/assignees/"
    sent = {"add": ["another-example"], "remove": ["sample-contributor"]}
    assert ok(Api(two).post(path, sent))["assignees"] == ["another-example"]
    assert writes(spy) == [] and saved() == ["another-example"]


@pytest.mark.parametrize(
    "sent",
    [
        {},
        {"add": [], "remove": []},
        {"add": "another-example"},
        {"add": ["../x"]},
        {"add": ["@none"]},
        {"add": ["another-example"], "remove": ["Another-Example"]},
        {"add": [f"person-{n}" for n in range(11)]},
    ],
)
def test_what_does_not_say_who_is_a_400(two, spy, sent):  # noqa: F811
    refused(Api(two).post(f"pulls/{pk()}/assignees/", sent), 400, "invalid")
    assert writes(spy) == []


def test_the_refusals_are_the_forms(two, spy):  # noqa: F811
    api, path = Api(two), f"pulls/{pk()}/assignees/"
    many = refused(api.post(path, {"add": [f"person-{n}" for n in range(10)]}), 400, "refused")
    assert "at most 10 assignees" in many["detail"]
    assert writes(spy) == []
    left_out = refused(api.post(path, {"add": ["no-access-example"]}), 502, "not_assigned")
    assert left_out["detail"].startswith("GitHub did not assign no-access-example.")
    assert left_out["assignees"] == ["sample-contributor"]


def test_someone_who_may_not_assign_on_github_is_refused(two, spy):  # noqa: F811
    api, path = Api(two), f"pulls/{pk()}/assignees/"
    assert api.post(path, {"add": ["@me"]}, csrf=False).status_code == 403
    switch(two, "example-dev")  # may only read it
    assert "triage" in refused(api.post(path, {"add": ["@me"]}), 403, "forbidden")["detail"]
    assert writes(spy) == []
    assert AuditEvent.objects.get(action=AuditEvent.ASSIGN_REFUSED).login == "example-dev"


# ---------------------------------------------------------------- with a token, and over MCP


@pytest.fixture
def tandem(gw):  # noqa: F811
    """A saved pull request of the demo project, in a repository "someone" may triage."""
    from pulls import sync

    gw.identities["someone"].permissions[TANDEM.lower()] = "triage"
    return sync.store_pull(gw.get_pull(TANDEM, 9004))


def test_a_change_with_a_token_is_on_record_with_the_token(script, tandem, bot):  # noqa: F811
    app = bot(FakeApp((201, ["someone"])))
    response = call(
        script, "post", f"pulls/{tandem.pk}/assignees/", script.secret, {"add": ["@me"]}
    )
    assert ok(response)["assignees"] == ["someone"]
    assert [(method, sent) for method, _, _, sent in app.sent] == [
        ("POST", {"assignees": ["someone"]})
    ]
    event = AuditEvent.objects.get(action=AuditEvent.ASSIGN)
    assert (event.login, event.via_token) == ("someone", script.token)


def test_a_read_only_token_changes_nobody(script, tandem, bot):  # noqa: F811
    app = bot(FakeApp())
    _, secret = made(script.token.user, scope=READ, name="reader")
    assert ok(call(script, "get", f"pulls/{tandem.pk}/", secret))["assignees"] == []
    path = f"pulls/{tandem.pk}/assignees/"
    refused(call(script, "post", path, secret, {"add": ["@me"]}), 403, "read_only_token")
    assert app.sent == []


def test_access_is_asked_of_github_at_each_change(script, gw, tandem, bot):  # noqa: F811
    app = bot(FakeApp())
    gw.identities["someone"].permissions[TANDEM.lower()] = "read"
    path = f"pulls/{tandem.pk}/assignees/"
    refused(call(script, "post", path, script.secret, {"add": ["@me"]}), 403, "forbidden")
    assert app.sent == []
    event = AuditEvent.objects.get(action=AuditEvent.ASSIGN_REFUSED)
    assert event.via_token == script.token


def test_where_only_their_sign_in_could_answer_a_token_is_told_so(
    script,  # noqa: F811
    gw,  # noqa: F811
    tandem,
    bot,  # noqa: F811
    monkeypatch,
):
    app = bot(FakeApp())
    monkeypatch.setattr(gw, "answers_permission", lambda repo: False)
    monkeypatch.setattr(gw, "repo_permission", lambda repo, login, token: "none")
    path = f"pulls/{tandem.pk}/assignees/"
    answer = call(script, "post", path, script.secret, {"add": ["@me"]})
    assert "only a browser session" in refused(answer, 403, "forbidden")["detail"]
    assert app.sent == []


def test_where_the_bot_is_not_installed_it_says_so(script, tandem, bot):  # noqa: F811
    app = bot(FakeApp(issued=None))
    path = f"pulls/{tandem.pk}/assignees/"
    refused(call(script, "post", path, script.secret, {"add": ["@me"]}), 409, "not_available")
    assert app.sent == []


def test_a_pull_request_they_may_not_see_is_a_404(script, tandem, bot):  # noqa: F811
    app = bot(FakeApp())
    type(tandem.repository).objects.filter(pk=tandem.repository_id).update(readable=False)
    path = f"pulls/{tandem.pk}/assignees/"
    refused(call(script, "post", path, script.secret, {"add": ["@me"]}), 404, "not_found")
    assert app.sent == []


def test_the_mcp_tools_read_and_change_them(connected, tandem, bot):  # noqa: F811
    app = bot(FakeApp((201, ["someone"]), (200, [])))
    mcp = Mcp(connected["access_token"])
    assert data(mcp.call("list_pull_requests", assignee="@me"))["count"] == 0
    done = mcp.call("change_assignees", id=tandem.pk, add=["@me"])
    assert done["isError"] is False and data(done)["assignees"] == ["someone"]
    mine = data(mcp.call("list_pull_requests", assignee="@me"))["results"]
    assert [row["id"] for row in mine] == [tandem.pk]
    assert data(mcp.call("get_pull_request", id=tandem.pk))["assignees"] == ["someone"]
    assert len(app.sent) == 1
    assert AuditEvent.objects.get(action=AuditEvent.ASSIGN).via_token.kind == MCP_ACCESS


def test_the_mcp_tool_refuses_as_the_api_does(connected, gw, tandem, bot):  # noqa: F811
    app = bot(FakeApp())
    mcp = Mcp(connected["access_token"])
    nobody = mcp.call("change_assignees", id=tandem.pk)
    assert nobody["isError"] is True and data(nobody)["code"] == "invalid"
    missing = mcp.call("change_assignees", id=999999, add=["@me"])
    assert missing["isError"] is True and data(missing)["code"] == "not_found"
    gw.identities["someone"].permissions.clear()
    no = mcp.call("change_assignees", id=tandem.pk, add=["@me"])
    assert no["isError"] is True and data(no)["code"] == "forbidden"
    assert app.sent == []
