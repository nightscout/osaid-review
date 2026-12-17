"""Access an administrator grants by hand (accounts.grants): each project's permission and group,
and that a grant counts exactly as a passed rule does, everywhere a decision is read."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import RequestFactory

from accounts import access, grants
from github import GitHubUnavailable
from github.fixtures import Identity
from registry import get_registry
from tests.conftest import make_gateway

TRIO_TEAM = "nightscout/trio-codeowners"
DENIED = "Access denied. osaid-review is limited to developers of its projects."


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        t = 1_000_000.0

        def advance(self, seconds):
            self.t += seconds

    clock = Clock()
    monkeypatch.setattr("accounts.access.now", lambda: clock.t)
    return clock


class Down:
    """A gateway that cannot be reached, counting how often it was tried."""

    def __init__(self):
        self.asked = 0

    def __getattr__(self, name):
        def unreachable(*args, **kwargs):
            self.asked += 1
            raise GitHubUnavailable("down")

        return unreachable


@pytest.fixture
def person(django_user_model):
    return django_user_model.objects.create_user("someone")


def group(project_key: str) -> Group:
    """The group sync made for the project (the first that carries its permission)."""
    grants.sync()
    return Group.objects.filter(permissions=grants.permission(project_key)).order_by("pk")[0]


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


# ---------------------------------------------------------------- the permissions and groups


def test_migrate_made_a_permission_and_a_group_for_every_project(db):
    for project in get_registry().projects:
        perm = grants.permission(project.key)
        assert perm is not None and perm.name == f"Can start {project.name} tests"
        assert list(Group.objects.filter(permissions=perm).values_list("name", flat=True)) == [
            f"{project.name} testers"
        ]


def test_sync_makes_them_and_running_it_again_makes_nothing(db):
    grants.permissions().delete()
    Group.objects.all().delete()
    made = grants.sync()
    assert 'the group "Trio testers"' in made and 'the permission "Can start Loop tests"' in made
    assert grants.sync() == []
    assert Group.objects.count() == len(get_registry().projects)


def test_a_renamed_group_is_not_made_again(db):
    testers = group("trio")
    testers.name = "People James trusts with the simulator"
    testers.save()
    assert grants.sync() == []
    assert not Group.objects.filter(name="Trio testers").exists()


def test_a_project_no_group_carries_gets_its_group_back(db):
    group("loop").delete()
    assert grants.sync() == ['the group "Loop testers"']
    emptied = group("trio")
    emptied.permissions.clear()
    assert grants.sync() == ['"Can start Trio tests" on "Trio testers"']


def test_the_command_says_what_it_made(db, capsys):
    group("nocturne").delete()
    call_command("sync_access_groups")
    assert 'Made the group "Nocturne testers".' in capsys.readouterr().out
    call_command("sync_access_groups")
    assert "Nothing to make" in capsys.readouterr().out


# ---------------------------------------------------------------- what a person was granted


def test_a_member_of_a_projects_group_is_granted_it_and_told_which_group(person):
    person.groups.add(group("trio"))
    assert grants.grants_for(person) == {"trio": grants.Grant("trio", ("Trio testers",), False)}
    decision = access.granted_decisions(person)["trio"]
    assert decision.allowed and decision.granted
    assert decision.reason == "an administrator added you to the group Trio testers"


def test_a_permission_of_their_own_grants_it_too(person):
    grants.sync()
    person.user_permissions.add(grants.permission("loop"))
    assert grants.grants_for(person) == {"loop": grants.Grant("loop", (), True)}
    reason = access.granted_decisions(person)["loop"].reason
    assert reason == "an administrator allowed you to start Loop tests"


def test_a_group_of_ones_own_may_carry_several_projects(person):
    grants.sync()
    both = Group.objects.create(name="Pump testers")
    both.permissions.add(grants.permission("trio"), grants.permission("loop"))
    person.groups.add(both, group("trio"))
    held = grants.grants_for(person)
    assert held["trio"].groups == ("Pump testers", "Trio testers")
    assert held["loop"].groups == ("Pump testers",)
    assert access.granted_decisions(person)["trio"].reason == (
        "an administrator added you to the groups Pump testers and Trio testers"
    )


def test_nothing_is_granted_to_an_inactive_user_or_just_for_being_a_superuser(django_user_model):
    boss = django_user_model.objects.create_superuser("boss")
    assert grants.grants_for(boss) == {}
    gone = django_user_model.objects.create_user("gone", is_active=False)
    gone.groups.add(group("trio"))
    assert grants.grants_for(gone) == {}


def test_the_permission_of_a_project_the_config_no_longer_has_grants_nothing(person):
    stale = Permission.objects.create(
        content_type=grants.content_type(), codename="start_retired", name="Can start old tests"
    )
    person.user_permissions.add(stale)
    assert grants.grants_for(person) == {}


def test_a_list_of_people_reads_the_same_answer_from_what_was_prefetched(
    person, django_user_model, django_assert_num_queries
):
    person.groups.add(group("trio"))
    person.user_permissions.add(grants.permission("loop"))
    grants.content_type()
    people = list(
        django_user_model.objects.prefetch_related("groups__permissions", "user_permissions")
    )
    expected = [grants.grants_for(person)]
    with django_assert_num_queries(0):
        assert [grants.grants_from_prefetch(p) for p in people] == expected


# ---------------------------------------------------------------- the decisions


class Recording:
    """Wraps a gateway and notes the access questions asked of it."""

    def __init__(self, inner):
        self.inner = inner
        self.asked: list[str] = []

    def __getattr__(self, name):
        attribute = getattr(self.inner, name)
        if name == "team_membership":

            def team(org, slug, login):
                self.asked.append(f"{org}/{slug}")
                return attribute(org, slug, login)

            return team
        if name == "repo_permission":

            def permission(repo, login, token):
                self.asked.append(repo)
                return attribute(repo, login, token)

            return permission
        return attribute


def test_a_grant_stands_in_for_the_rule_and_github_is_asked_only_about_the_rest(
    person, use_gateway
):
    person.groups.add(group("trio"))
    recorded = use_gateway(Recording(make_gateway()))
    decisions = access.project_decisions(request_for(person))
    assert decisions["trio"].allowed and decisions["trio"].granted
    assert not decisions["loop"].allowed and not decisions["loop"].granted
    # Trio is granted, so GitHub is asked about every other project and nothing about Trio
    assert recorded.asked[:2] == ["LoopKit/LoopWorkspace", "nightscout/nocturne"]
    assert "nightscout/Trio" not in recorded.asked
    assert TRIO_TEAM not in recorded.asked
    assert access.start_projects(request_for(person)) == frozenset({"trio"})


def test_a_rule_github_answers_still_passes_as_it_did(person, use_gateway):
    use_gateway(make_gateway(someone=Identity(teams={TRIO_TEAM})))
    decision = access.project_decisions(request_for(person))["trio"]
    assert decision.allowed and not decision.granted
    assert decision.reason == f"you are in {TRIO_TEAM}"


def test_someone_granted_every_project_needs_nothing_of_github(person, use_gateway):
    person.groups.add(*(group(key) for key in get_registry().project_keys))
    down = use_gateway(Down())
    decisions = access.project_decisions(request_for(person))
    assert all(d.allowed and d.granted for d in decisions.values())
    assert access.decide_now(request_for(person), "loop").allowed
    assert down.asked == 0


def test_starting_goes_by_the_grant_as_it_is_now(person, use_gateway):
    use_gateway(make_gateway())
    testers = group("loop")
    assert not access.decide_now(request_for(person), "loop").allowed
    person.groups.add(testers)
    assert access.decide_now(request_for(person), "loop").granted
    person.groups.remove(testers)
    assert not access.decide_now(request_for(person), "loop").allowed


# ---------------------------------------------------------------- the gate and the pages


def test_a_person_who_passes_no_rule_gets_in_once_they_are_in_a_group(client, person, use_gateway):
    use_gateway(make_gateway())
    person.groups.add(group("loop"))
    client.force_login(person)
    assert client.get("/").status_code == 200
    page = client.get("/strategies/").content.decode()
    assert "An administrator added you to the group Loop testers." in page
    assert "An administrator of osaid-review can also allow a person by hand." in page


def saved_answers(login="example-dev"):
    from housekeeping.models import AccessDecision

    return AccessDecision.objects.get(login=login, kind="browser")


def test_adding_someone_takes_effect_on_their_next_page_not_ten_minutes_later(
    local_client, django_user_model, use_gateway, clock
):
    use_gateway(make_gateway(**{"example-dev": Identity(teams={TRIO_TEAM})}))
    assert local_client.get("/").status_code == 200
    stored = saved_answers()
    assert [key for key, d in stored.decisions.items() if d["allowed"]] == ["trio"]

    django_user_model.objects.get(username="example-dev").groups.add(group("loop"))
    clock.advance(5)
    page = local_client.get("/strategies/").content.decode()
    assert "An administrator added you to the group Loop testers." in page
    assert saved_answers().checked_at == stored.checked_at  # GitHub not asked


def test_removing_someone_takes_effect_on_their_next_page_too(
    local_client, django_user_model, use_gateway, clock
):
    use_gateway(make_gateway(**{"example-dev": Identity()}))  # passes no rule at all
    assert local_client.get("/").status_code == 403
    user = django_user_model.objects.get(username="example-dev")
    testers = group("trio")
    user.groups.add(testers)
    assert local_client.get("/").status_code == 200
    access.refresh_everyone()  # housekeeping reads it again, and now saves the grant
    assert local_client.get("/").status_code == 200
    assert saved_answers().decisions["trio"]["granted"] is True

    user.groups.remove(testers)
    clock.advance(5)  # well inside ten minutes
    response = local_client.get("/")
    assert response.status_code == 403
    assert DENIED in response.content.decode()


def test_an_outage_does_not_shut_out_someone_granted_every_project(client, person, use_gateway):
    person.groups.add(*(group(key) for key in get_registry().project_keys))
    use_gateway(Down())
    client.force_login(person)
    assert client.get("/strategies/").status_code == 200
